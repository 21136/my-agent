from __future__ import annotations

from threading import Event
from types import SimpleNamespace
import asyncio
import uuid
import pytest
from multi_project_detail_paging import list_authorized_project_item_page
from multi_project_work_record_authorization import authorize_project_record_sources
from multi_project_work_record_bindings import AuthorizedProjectRecordSource
from project_switch import record_project_session
from tests.test_multi_project_work_records_overview_api import _fixture
from work_records import WorkRecordStore


def test_authorized_pages_are_revision_bound_and_read_only(tmp_path):
    parent, projects = _fixture(tmp_path)
    project_id, session, _, _ = projects[0]
    store = WorkRecordStore(session)
    for index in range(6):
        store.create_item(title=f"extra {index}", scope={"kind": "project", "project_id": project_id})
    sources = authorize_project_record_sources(parent, [project_id], confirm_fn=lambda *_: "y", cancel_event=Event())
    source = sources[project_id]
    before = source.store.snapshot()
    first = list_authorized_project_item_page(parent, project_id, source, page_size=3, cancel_event=Event())
    second = list_authorized_project_item_page(parent, project_id, source, page_size=3,
                                                cursor=first["next_cursor"], cancel_event=Event())
    third = list_authorized_project_item_page(parent, project_id, source, page_size=3,
                                               cursor=second["next_cursor"], cancel_event=Event())
    assert first["total"] == 7 and first["has_more"] is True
    assert second["offset"] == 3
    assert {item["item_id"] for item in first["items"]}.isdisjoint(item["item_id"] for item in second["items"])
    assert all(set(row) == {"item_id", "title", "priority", "status", "requirement_count",
                            "requirements", "omitted_requirement_count", "current_results"} for row in first["items"])
    assert all(set(req) == {"id", "text", "status", "dependencies", "claim"}
               for item in first["items"] for req in item["requirements"])
    complete = list_authorized_project_item_page(parent, project_id, source, page_size=20, cancel_event=Event())
    detail = next(row for row in complete["items"] if row["item_id"] == projects[0][2]["item_id"])
    assert detail["requirements"][0]["text"] == f"change {project_id}"
    assert detail["requirements"][0]["status"] == "unknown"
    assert detail["requirements"][0]["dependencies"] == []
    assert detail["requirements"][0]["claim"] is None
    assert detail["current_results"][0]["status"] == "unknown"
    assert source.store.snapshot() == before
    with pytest.raises((ValueError, PermissionError)):
        list_authorized_project_item_page(parent, project_id, source, page_size=3, cursor="not-a-cursor", cancel_event=Event())
    with pytest.raises(PermissionError):
        list_authorized_project_item_page(parent, "other", source, page_size=3, cancel_event=Event())
    forged = AuthorizedProjectRecordSource(source.authorization_id, source.conversation_id,
                                            source.project_id, source.store)
    with pytest.raises(PermissionError):
        list_authorized_project_item_page(parent, project_id, forged, page_size=3, cancel_event=Event())
    cancelled = Event()
    cancelled.set()
    with pytest.raises(PermissionError):
        list_authorized_project_item_page(parent, project_id, source, page_size=3, cancel_event=cancelled)
    store.create_item(title="changes revision", scope={"kind": "project", "project_id": project_id})
    with pytest.raises(PermissionError):
        list_authorized_project_item_page(parent, project_id, source, page_size=3, cursor=first["next_cursor"], cancel_event=Event())
    record_project_session(parent.paths, project_id, projects[1][1].conversation_id)
    with pytest.raises(PermissionError):
        list_authorized_project_item_page(parent, project_id, source, page_size=3, cancel_event=Event())
