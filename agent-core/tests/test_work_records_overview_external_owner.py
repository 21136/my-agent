from __future__ import annotations

import json
import sys
from pathlib import Path
from threading import Event

_CORE = Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from multi_project_work_record_authorization import authorize_project_record_sources
from multi_project_work_records_overview_api import query_authorized_project_records_overview
from paths import AgentPaths
from project_switch import record_project_session
from session import Session, SessionMeta, create_new
from work_records import WorkRecordStore, _WORK_RECORD_PROCESS_INSTANCE_ID


def _fixture(root: Path):
    paths = AgentPaths(root, root / "workspace", root / "data", root / "evolve")
    paths.workspace.mkdir(parents=True)
    paths.evolve.mkdir(parents=True)
    (paths.workspace / "project-alpha").mkdir()
    parent = create_new(paths, conversation_id="20261201-11111111")
    source_id = "20261201-22222222"
    source = Session(source_id, paths.data / "sessions" / source_id, "", SessionMeta(project_id="project-alpha"), [], paths)
    source.session_dir.mkdir(parents=True)
    source.save()
    record_project_session(paths, "project-alpha", source_id)
    store = WorkRecordStore(source)
    item = store.create_item(title="source work", scope={"kind": "project", "project_id": "project-alpha"})
    requirement = store.add_requirement(item["item_id"], "run task", event_id="source-req")
    return paths, parent, source, store, item, requirement


def _query(parent: Session, project_id="project-alpha"):
    sources = authorize_project_record_sources(parent, [project_id], confirm_fn=lambda *_: "y", cancel_event=Event())
    before = sources[project_id].store.snapshot()
    result = query_authorized_project_records_overview(parent, [project_id], sources, cancel_event=Event())
    after = sources[project_id].store.snapshot()
    return result, before, after


def _row(result, requirement_id):
    return next(req for group in result["groups"] for item in group["items"]
                for req in item["requirements"] if req["requirement_id"] == requirement_id)


def test_authorized_overview_projects_foreign_in_progress_as_unknown_without_writing(tmp_path):
    _paths, parent, _source, store, item, requirement = _fixture(tmp_path)
    store.begin_requirement_run(item["item_id"], requirement["requirement_id"],
                                run_id="foreign-run", expected_current_run_id=None)
    store._mutate(lambda data: (
        next(req for req in data["items"][0]["requirements"]
             if req["requirement_id"] == requirement["requirement_id"]).__setitem__("execution_owner_id", "other-process"), True))
    result, before, after = _query(parent)

    assert result["state"] == "visible"
    assert _row(result, requirement["requirement_id"])["status"] == "unknown"
    assert before == after
    assert store.get_item(item["item_id"])["requirements"][0]["status"] == "in_progress"


def test_authorized_overview_preserves_same_process_in_progress_and_claimed_state(tmp_path):
    _paths, parent, _source, store, item, requirement = _fixture(tmp_path)
    store.begin_requirement_run(item["item_id"], requirement["requirement_id"],
                                run_id="local-run", expected_current_run_id=None)
    result, before, after = _query(parent)
    assert _row(result, requirement["requirement_id"])["status"] == "in_progress"
    assert before == after

    # A claim without a started run is still a durable exclusion marker and must
    # not be changed by a read-only overview query.
    queued_item = store.create_item(title="claimed work", scope={"kind": "project", "project_id": "project-alpha"})
    queued = store.add_requirement(queued_item["item_id"], "queued task", event_id="queued-req")
    revision = store.with_locked_data(lambda data: data["revision"])
    store.claim_scheduled_requirement("project-alpha", queued_item["item_id"], queued["requirement_id"],
        expected_revision=revision, owner_id="worker", reservation_id="reservation", parent_run_id="parent-run")
    result, before, after = _query(parent)
    assert before == after
    assert _row(result, queued["requirement_id"])["status"] == "pending"
    assert store.get_item(queued_item["item_id"])["requirements"][0]["schedule_claim"]["state"] == "claimed"


def test_authorized_overview_does_not_infer_owner_from_unknown_or_missing_owner(tmp_path):
    _paths, parent, _source, store, item, requirement = _fixture(tmp_path)
    store.begin_requirement_run(item["item_id"], requirement["requirement_id"],
                                run_id="unowned-run", expected_current_run_id=None)
    store._mutate(lambda data: (
        next(req for req in data["items"][0]["requirements"]
             if req["requirement_id"] == requirement["requirement_id"]).pop("execution_owner_id"), True))
    result, before, after = _query(parent)
    assert _row(result, requirement["requirement_id"])["status"] == "in_progress"
    assert before == after

    store._mutate(lambda data: (
        next(req for req in data["items"][0]["requirements"]
             if req["requirement_id"] == requirement["requirement_id"]).__setitem__("execution_owner_id", _WORK_RECORD_PROCESS_INSTANCE_ID), True))
    result, before, after = _query(parent)
    assert _row(result, requirement["requirement_id"])["status"] == "in_progress"
    assert before == after
