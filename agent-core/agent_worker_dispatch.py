"""Live project worker bindings and the trusted dispatch path for one parent Agent."""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading
from typing import Any, Callable
from ws_chat_contract import ProjectWorkerActivityEvent

from session import Session
from tools.schema import ToolErrorCode, ToolResult, tool_fail, tool_ok
from agent_worker_records import (
    _ProjectWorkerRecordMatchError,
    _match_project_worker_tasks_to_existing_requirements,
    _project_worker_task_identity,
    _worker_lifecycle_finish_reason,
    _CurrentDialogueWorkerRecordWriteError,
    _latest_current_user_request,
    _requests_independent_current_dialogue_worker_record,
    _independent_target_is_explicit_in_current_request,
    _create_current_dialogue_worker_records,
    _serialize_project_worker_read_attempts,
    _serialize_project_worker_scope_error,
    _record_current_dialogue_worker_lifecycle,
    _record_current_dialogue_worker_unknown,
    reconcile_project_worker_batch_outcomes,
)


class ProjectWorkerDispatch:
    """Uses the parent Agent's live session and executor; never caches a second binding."""

    def bind_project_worker_live_context(
        self, run_id: str, turn_epoch: int,
        live_binding_check: Callable[[Session, str, int], bool],
        expires_in_seconds: float | None = None,
    ) -> None:
        """Bind the live context for project workers.

        Args:
            run_id: Parent run ID
            turn_epoch: Turn epoch number
            live_binding_check: Function to verify live binding
            expires_in_seconds: Optional expiry time in seconds from now (None = no expiry)
        """
        import time
        if (type(run_id) is not str or not run_id or type(turn_epoch) is not int
                or turn_epoch <= 0 or not callable(live_binding_check)):
            self._project_worker_live_binding = None
            return
        expires_at = time.monotonic() + expires_in_seconds if expires_in_seconds is not None else None
        if self._project_worker_live_binding is None or self._project_worker_live_binding[:2] != (run_id, turn_epoch):
            self._workspace_dispatches.clear()
        self._project_worker_live_binding = (run_id, turn_epoch, live_binding_check, expires_at)

    def bind_project_worker_work_record_context(
        self, store: Any, execution: Any, run_id: str, turn_epoch: int,
    ) -> None:
        """Bind only a server-captured work-record run to this active host turn."""
        self._project_worker_work_record_required = True
        self._project_worker_work_record_context = None
        self._project_worker_work_record_used = False
        self._project_worker_work_record_result = None
        self._project_worker_verification_result = None
        from record_flow.work_record_settlement import BoundExecution
        live = self._project_worker_live_binding
        # Handle new 4-tuple format (run_id, turn_epoch, check, expires_at) or old 3-tuple
        live_run_id, live_turn_epoch = live[:2] if live is not None else (None, None)
        if (
            type(execution) is BoundExecution
            and live is not None
            and live_run_id == run_id
            and live_turn_epoch == turn_epoch
            and execution.session_id == self.session.conversation_id
            and execution.run_id == run_id
            and getattr(store, "_session", None) is self.session
            and callable(getattr(store, "_validate_scope", None))
        ):
            self._project_worker_work_record_context = (store, execution)
            self.session.meta.work_record_item_id = execution.item_id
            self.session.meta.work_record_requirement_id = execution.requirement_id

    def clear_project_worker_live_context(self, run_id: str, turn_epoch: int) -> None:
        binding = self._project_worker_live_binding
        # Handle both 3-tuple (old) and 4-tuple (new) formats
        if binding is not None and binding[:2] == (run_id, turn_epoch):
            host = self.project_worker_host
            release = getattr(host, "release_parent_run", None)
            if callable(release):
                release(
                    conversation_id=self.session.conversation_id,
                    parent_run_id=run_id,
                    turn_epoch=turn_epoch,
                )
            self._project_worker_live_binding = None
            self._workspace_dispatches.clear()
            self._project_worker_work_record_context = None
            self._project_worker_work_record_required = False
            self._project_worker_work_record_used = False
            self._project_worker_work_record_result = None
            self._project_worker_verification_result = None
            from skill_runtime import clear_work_record_skill_meta

            clear_work_record_skill_meta(self.session)

    def _live_worker_parent(self) -> tuple[str, int] | None:
        import time

        binding = self._project_worker_live_binding
        if binding is None:
            return None
        run_id, epoch, check = binding[:3]
        if len(binding) > 3 and binding[3] is not None and time.monotonic() >= binding[3]:
            return None
        try:
            if check(self.session, run_id, epoch) is True and self._project_worker_live_binding is binding:
                return run_id, epoch
        except Exception:
            return None
        return None

    def get_active_workers(self) -> list[dict[str, Any]]:
        parent = self._live_worker_parent()
        if parent is None or self.project_worker_host is None:
            return []
        return self.project_worker_host.parent_worker_snapshot(self.session, *parent)

    def cancel_worker(self, project_id: str, task_id: str | None = None) -> str:
        """The legacy 'cancelled' result means a signal was accepted, not terminal settlement."""
        parent = self._live_worker_parent()
        if parent is None:
            return 'not_found'
        try:
            statuses = self.project_worker_host.cancel_parent_workers(self.session, *parent, project_id, task_id)
        except Exception:
            return 'error'
        if 'signal_set' in statuses:
            return 'cancelled'
        if statuses and all(status == 'already_finished' for status in statuses):
            return 'already_finished'
        return 'not_found'

    def _dispatch_project_workers_tool(self, arguments: dict[str, Any]) -> ToolResult:
        from uuid import uuid4
        from worker_dispatch_request import InvalidWorkerRequest, parse_worker_batch

        def denied(code: str) -> ToolResult:
            return tool_fail("run_project_workers", ToolErrorCode.PERMISSION_DENIED, code)

        try:
            batch = parse_worker_batch(arguments)
        except InvalidWorkerRequest as exc:
            return denied(str(exc))
        requests = batch.requests
        schedule_candidates = batch.schedule_candidates
        schedule_claim_requested = bool(schedule_candidates)
        independent_spec = batch.independent_write
        requested_tests = batch.requested_tests
        if independent_spec is not None and not _independent_target_is_explicit_in_current_request(
            self.session, independent_spec["target_path"],
        ):
            return denied("independent file target must be explicitly named in the current user request; ask first")
        if (self.session.meta.turn_mode != "agent"
                or getattr(self.session, "_ordinary_work_intent", None) != "execute"):
            return denied("current turn is not authorized for project execution")
        binding = self._project_worker_live_binding
        host = self.project_worker_host
        confirm_fn = getattr(self.executor, "confirm_fn", None)
        if binding is None or host is None or not callable(confirm_fn) or self.cancel_event.is_set():
            return denied("trusted live project-worker host or confirmation bridge is unavailable")

        # Check binding expiry
        import time
        if len(binding) >= 4 and binding[3] is not None:
            if time.monotonic() >= binding[3]:
                self._project_worker_live_binding = None
                return denied("project worker binding has expired")

        run_id, turn_epoch, live_binding_check = binding[:3]
        if requested_tests and (len(requests) != 1 or not self._project_worker_work_record_required):
            return denied("pytest target requires one explicitly bound recorded requirement")
        multi_project_batch = None
        if len({request.project_id for request in requests}) > 1:
            # Keep each proposal separate: a later refusal must not be attributed
            # to an earlier batch that crossed the worker-start boundary.
            multi_project_batch = {"requested": tuple(
                (request.task_id, request.project_id) for request in requests
            ), "started": set()}
            with self._multi_project_batch_lock:
                self._multi_project_batch_records.append(multi_project_batch)
                self._multi_project_batch_requested = True
        if not requests:
            from project_workers.project_worker_independent import run_independent_write_from_host
            result = run_independent_write_from_host(
                self.executor,
                worker_host=host,
                target_path=independent_spec["target_path"],
                content=independent_spec["content"],
                host_binding_check=lambda: live_binding_check(self.session, run_id, turn_epoch) is True,
                cancel_event=self.cancel_event,
            )
            if not result.ok:
                error = result.error
                return tool_fail(
                    "run_project_workers",
                    error.code if error is not None else "independent_write_failed",
                    error.message if error is not None else "independent file write did not complete",
                    details=error.details if error is not None else None,
                )
            return tool_ok("run_project_workers", {
                "status": "independent_write_returned",
                "acceptance_status": "not_run",
                "independent_write": result.to_dict(),
                "workers": [],
            })
        worker_record_binding = None
        worker_batch_bindings = None
        worker_batch_created_rows = None
        worker_batch_created_store = None
        worker_batch_reservations = None
        worker_batch_unlinked = False
        worker_batch_tracking_mode = None
        worker_batch_start_fn = None
        linked_schedule_sources = {}
        linked_schedule_claims = {}
        if self._project_worker_work_record_required and len(requests) == 1:
            record_context = self._project_worker_work_record_context
            if record_context is None:
                return denied("recorded worker turn lacks a trusted requirement/run binding")
            if self._project_worker_work_record_used:
                return denied("recorded worker binding is single-use for this parent run")
            if len(requests) != 1:
                return denied("a single recorded requirement cannot be bound to a multi-worker batch")
            store, execution = record_context
            request = requests[0]
            try:
                from project_workers.project_worker_work_record_settlement import ProjectWorkerWorkRecordBinding
                from record_flow.work_record_settlement import BoundExecution
                if (type(execution) is not BoundExecution
                        or execution.session_id != self.session.conversation_id
                        or execution.run_id != run_id
                        or store._session is not self.session):
                    raise ValueError("captured work-record identity changed")
                store._validate_scope()
                item = store.get_item(execution.item_id)
                scope = item.get("scope") if type(item) is dict else None
                requirements = item.get("requirements") if type(item) is dict else None
                requirement = next((row for row in requirements or []
                                    if type(row) is dict
                                    and row.get("requirement_id") == execution.requirement_id), None)
                if (type(scope) is not dict or scope.get("kind") != "project"
                        or scope.get("project_id") != request.project_id
                        or type(requirement) is not dict
                        or requirement.get("current_run_id") != run_id
                        or type(requirement.get("text")) is not str):
                    raise ValueError("requirement, project, or current run does not match")
                link_preview = json.dumps({
                    "session_id": execution.session_id,
                    "run_id": execution.run_id,
                    "item_id": execution.item_id,
                    "requirement_id": execution.requirement_id,
                    "requirement": requirement["text"],
                    "project_id": request.project_id,
                    "task_id": request.task_id,
                    "worker_task": request.task,
                }, ensure_ascii=False, indent=2)
                link_choice = confirm_fn(
                    "WORK_RECORD_LINK_CONFIRM\n任务与工作记录绑定确认：以下唯一 worker task 将关联到已确认的现有 requirement/run；"
                    "不会创建或改写工作记录，要求完成和验证仍未知。\n" + link_preview,
                    False,
                )
                if type(link_choice) is not str or link_choice != "y":
                    return denied("worker task-to-requirement binding was not explicitly confirmed")
                worker_batch_reservations = host.reserve_many(
                    self.session, requests, parent_run_id=run_id, turn_epoch=turn_epoch,
                    live_binding_check=live_binding_check,
                )
                if len(worker_batch_reservations) != 1:
                    raise ValueError("single worker reservation unavailable")
                worker_record_binding = ProjectWorkerWorkRecordBinding(
                    execution, request, reservation=worker_batch_reservations[0],
                )
                self._project_worker_work_record_used = True
            except Exception:
                return denied("trusted task-to-requirement binding is unavailable or stale")

        if worker_record_binding is None:
            from multi_project_work_record_authorization import authorize_project_record_sources
            from multi_project_work_record_bindings import (
                ConversationWorkRecordBindings,
                ExistingTaskBinding,
            )

            def confirm_record_gate(preview: str, label: str) -> str:
                if self.cancel_event.is_set() or live_binding_check(self.session, run_id, turn_epoch) is not True:
                    return "n"
                try:
                    choice = host._serialized_confirm(
                        confirm_fn, self.cancel_event, f"{label}\n{preview}", False,
                    )
                except Exception:
                    return "n"
                return choice if (not self.cancel_event.is_set()
                                  and live_binding_check(self.session, run_id, turn_epoch) is True) else "n"

            def confirm_unlinked_execution(reason: str) -> bool:
                preview = json.dumps({
                    "reason": reason,
                    "tasks": [{
                        "project_id": request.project_id,
                        "task": request.task,
                        "read_targets": list(request.read_targets),
                        "write_targets": list(request.write_targets),
                    } for request in requests],
                    "record_access": "none; do not read or write work-record sidecars",
                    "record_effect": "unlinked; no task-to-requirement binding or lifecycle tracking",
                    "execution_gates": [
                        "this record decision does not authorize project reads, model disclosure, or writes",
                        "before multi-worker dispatch, a separate confirmation page will show every per-project task, exact read/write target, endpoint, and data category",
                        "only that separately confirmed batch scope may reuse disclosed data and listed targets during its live run; ToolExecutor, write policy, leases, source snapshots, and readback remain active",
                    ],
                    "acceptance": "not_run",
                }, ensure_ascii=False, indent=2)
                choice = confirm_record_gate(
                    preview,
                    "PROJECT_WORKER_UNLINKED_EXECUTION_CONFIRM\n是否不关联工作记录、按以下范围继续执行？"
                    "这不会读取/创建/绑定工作记录，也不会记录 worker 生命周期；现有项目范围、外发和写入确认仍全部保留。",
                )
                return choice == "y"

            def confirm_current_dialogue_tracking(reason: str) -> bool:
                original_request = _latest_current_user_request(self.session)
                if original_request is None:
                    return False
                preview = json.dumps({
                    "reason": reason,
                    "original_user_request": original_request,
                    "current_conversation_id": self.session.conversation_id,
                    "record_scope": "independent WorkRecord item in the current dialogue only",
                    "tasks": [{
                        "project_id": request.project_id,
                        "task": request.task.strip(),
                        "read_targets": list(request.read_targets),
                        "write_targets": list(request.write_targets),
                    } for request in requests],
                    "project_assignment": "user-confirmed descriptive ownership; not a file permission grant",
                    "other_project_sessions": "no WorkRecordStore is read or written by this creation path",
                    "record_effect": "preserve original request plus one requirement per worker in the current dialogue",
                    "failure_boundary": "if the complete record batch cannot be persisted, no worker is dispatched",
                    "execution_gates": [
                        "this record decision only stores the original request and per-project task descriptions in the current dialogue; it grants no project access",
                        "before multi-worker dispatch, a separate confirmation page will show every per-project task, exact read/write target, endpoint, and data category",
                        "only that separately confirmed batch scope may reuse disclosed data and listed targets during its live run; ToolExecutor, write policy, leases, source snapshots, and readback remain active",
                    ],
                    "acceptance": "not_run",
                }, ensure_ascii=False, indent=2)
                return confirm_record_gate(
                    preview,
                    "CURRENT_DIALOGUE_WORK_RECORD_BATCH_CONFIRM\n是否将原始请求和以下逐项任务/项目归属记录到当前对话？"
                    "只写当前 Session 的独立事项，不修改任何项目 Session，也不扩大 worker 文件权限。",
                ) == "y"

            def create_current_dialogue_tracking(reason: str):
                nonlocal requests, worker_batch_created_rows, worker_batch_created_store
                nonlocal worker_batch_reservations, worker_batch_tracking_mode, worker_batch_start_fn
                original_request = _latest_current_user_request(self.session)
                if original_request is None:
                    return denied("CURRENT_DIALOGUE_RECORD_FAILED: original user request is unavailable; no worker was dispatched.")
                if not confirm_current_dialogue_tracking(reason):
                    return False
                if self.cancel_event.is_set() or live_binding_check(self.session, run_id, turn_epoch) is not True:
                    return denied("CURRENT_DIALOGUE_RECORD_CANCELLED: no worker was dispatched.")
                try:
                    store, item_id, original_requirement_id, task_rows, bound_requests, batch_digest = (
                        _create_current_dialogue_worker_records(
                            self.session, original_request, requests,
                            parent_run_id=run_id, turn_epoch=turn_epoch,
                            continue_check=lambda: (
                                not self.cancel_event.is_set()
                                and live_binding_check(self.session, run_id, turn_epoch) is True
                            ),
                        )
                    )
                except _CurrentDialogueWorkerRecordWriteError as exc:
                    item_note = f" item_id={exc.item_id}" if exc.item_id else ""
                    if exc.cancelled:
                        return denied(
                            "CURRENT_DIALOGUE_RECORD_CANCELLED_PARTIAL: no worker was dispatched; "
                            f"the original request/item may be persisted with {exc.persisted_task_count}/{exc.task_count} task requirements.{item_note}"
                        )
                    if exc.uncertain:
                        return denied(
                            "CURRENT_DIALOGUE_RECORD_WRITE_UNCERTAIN: commit/readback could not be reconciled; "
                            f"a partial current-dialogue item may exist.{item_note} No worker was dispatched; inspect before retry."
                        )
                    return denied(
                        "CURRENT_DIALOGUE_RECORD_PARTIAL: no worker was dispatched; "
                        f"{exc.persisted_task_count}/{exc.task_count} task requirements were confirmed persisted.{item_note} "
                        "Do not claim the complete batch is tracked; inspect/retry the same confirmed batch."
                    )
                except Exception:
                    return denied(
                        "CURRENT_DIALOGUE_RECORD_CREATE_FAILED: the record batch was not confirmed complete; "
                        "no worker was dispatched."
                    )
                try:
                    reservations = host.reserve_many(
                        self.session, bound_requests,
                        parent_run_id=run_id, turn_epoch=turn_epoch,
                        live_binding_check=live_binding_check,
                    )
                except Exception:
                    return denied(
                        f"CURRENT_DIALOGUE_RECORD_SAVED_NOT_DISPATCHED: item {item_id} contains the confirmed request/tasks, "
                        "but host worker identities could not be reserved; no worker was dispatched."
                    )
                rows_by_reservation = {
                    reservation.reservation_id: row
                    for row, reservation in zip(task_rows, reservations)
                }

                def begin_reserved_requirement(request, reservation):
                    row = rows_by_reservation.get(reservation.reservation_id)
                    if (row is None or request.project_id != row["project_id"]
                            or request.task_id != row["task_id"] or request.task != row["task_input"]
                            or reservation.project_id != row["project_id"]
                            or reservation.task_id != row["task_id"]
                            or reservation.parent_run_id != run_id
                            or reservation.turn_epoch != turn_epoch
                            or reservation.conversation_id != self.session.conversation_id):
                        return False
                    try:
                        if (self.cancel_event.is_set()
                                or live_binding_check(self.session, run_id, turn_epoch) is not True):
                            return False
                        started_requirement = store.begin_requirement_run(
                            item_id, row["requirement_id"],
                            run_id=reservation.worker_run_id,
                            expected_current_run_id=row.get("current_run_id"),
                            expected_requirement_text=row["task_input"],
                        )
                    except Exception:
                        return False
                    return (type(started_requirement) is dict
                            and started_requirement.get("current_run_id") == reservation.worker_run_id
                            and started_requirement.get("status") == "in_progress")

                worker_batch_start_fn = begin_reserved_requirement
                worker_batch_created_rows = []
                for row, reservation in zip(task_rows, reservations):
                    persisted = dict(row)
                    persisted.update({
                        "task_id": reservation.task_id,
                        "worker_id": reservation.worker_id,
                        "worker_run_id": reservation.worker_run_id,
                        "run_id": reservation.worker_run_id,
                        "reservation_id": reservation.reservation_id,
                        "parent_run_id": reservation.parent_run_id,
                        "turn_epoch": reservation.turn_epoch,
                        "record_mode": "created_current_dialogue",
                    })
                    worker_batch_created_rows.append(persisted)
                worker_batch_created_store = store
                worker_batch_reservations = reservations
                worker_batch_tracking_mode = "created_current_dialogue"
                requests = bound_requests
                return True

            project_ids = tuple(dict.fromkeys(request.project_id for request in requests))
            if (not schedule_claim_requested
                    and _requests_independent_current_dialogue_worker_record(self.session)):
                tracking_result = create_current_dialogue_tracking(
                    "the user explicitly requested an independent current-dialogue work record",
                )
                if isinstance(tracking_result, ToolResult):
                    return tracking_result
                if tracking_result is False:
                    return denied(
                        "CURRENT_DIALOGUE_RECORD_NOT_AUTHORIZED: the requested independent record was not confirmed; "
                        "no worker was dispatched."
                    )
                authorized_sources = None
                matches = None
            else:
                try:
                    authorized_sources = authorize_project_record_sources(
                        self.session, project_ids,
                        confirm_fn=lambda preview, _allow: confirm_record_gate(
                            preview, "WORK_RECORD_SOURCE_READ_CONFIRM",
                        ),
                        cancel_event=self.cancel_event,
                    )
                except Exception:
                    if schedule_claim_requested:
                        return denied(
                            "SCHEDULE_CANDIDATE_SOURCE_NOT_AUTHORIZED: the exact source Session could not be "
                            "authorized; no fallback record, unlinked execution, or worker dispatch is allowed."
                        )
                    if self.cancel_event.is_set():
                        return denied("WORK_RECORD_SOURCE_READ_CANCELLED: the batch was not dispatched.")
                    tracking_result = create_current_dialogue_tracking(
                        "existing project-session records were not authorized or unavailable",
                    )
                    if isinstance(tracking_result, ToolResult):
                        return tracking_result
                    if tracking_result is False:
                        if not confirm_unlinked_execution("current-dialogue record creation was declined"):
                            return denied(
                                "WORK_RECORD_SOURCE_READ_NOT_AUTHORIZED: current-dialogue tracking and unlinked execution "
                                "were both declined; no project file or worker action occurred."
                            )
                        worker_batch_unlinked = True
                    else:
                        authorized_sources = None
                        matches = None

            if not worker_batch_unlinked and worker_batch_tracking_mode is None:
                try:
                    matches = _match_project_worker_tasks_to_existing_requirements(requests, authorized_sources)
                except _ProjectWorkerRecordMatchError as exc:
                    reason = f"WORK_RECORD_REQUIREMENT_{exc.reason.upper()}"
                    if schedule_claim_requested:
                        return denied(
                            f"SCHEDULE_CANDIDATE_NOT_BINDABLE: {reason} for exact selected candidate; "
                            "no fallback record, unlinked execution, or worker dispatch is allowed."
                        )
                    if self.cancel_event.is_set():
                        return denied(f"{reason}: no worker was dispatched.")
                    tracking_result = create_current_dialogue_tracking(
                        f"{reason} for project {exc.project_id}; exact-text-only matching found no unique record",
                    )
                    if isinstance(tracking_result, ToolResult):
                        return tracking_result
                    if tracking_result is False:
                        if not confirm_unlinked_execution(f"current-dialogue tracking was declined after {reason}"):
                            return denied(
                                f"{reason}: current-dialogue tracking and unlinked execution were declined; "
                                "no record was created and no worker was dispatched."
                            )
                        worker_batch_unlinked = True
                except Exception:
                    if schedule_claim_requested:
                        return denied(
                            "SCHEDULE_CANDIDATE_SOURCE_UNREADABLE: the exact selected candidate could not be "
                            "verified; no fallback record, unlinked execution, or worker dispatch is allowed."
                        )
                    if self.cancel_event.is_set():
                        return denied("WORK_RECORD_SOURCE_UNREADABLE: no worker was dispatched.")
                    tracking_result = create_current_dialogue_tracking(
                        "authorized historical source could not be verified",
                    )
                    if isinstance(tracking_result, ToolResult):
                        return tracking_result
                    if tracking_result is False:
                        if not confirm_unlinked_execution("current-dialogue tracking was declined after source verification failed"):
                            return denied(
                                "WORK_RECORD_SOURCE_UNREADABLE: no new record or worker action occurred."
                            )
                        worker_batch_unlinked = True

            if not worker_batch_unlinked and worker_batch_tracking_mode is None:
                if schedule_claim_requested:
                    # Rebuild a complete fresh preview only from the exact, authorized
                    # source stores. This is identity/priority metadata only; worker task
                    # text and both target lists remain the explicit tool arguments.
                    try:
                        from record_flow.work_records_schedule_preview import build_schedule_preview, pick_distinct_project_schedule_batch
                        schedule_groups = []
                        for project_id, source in authorized_sources.items():
                            source.store.validate_scope()
                            source_items = source.store.list_items()
                            source.store.validate_scope()
                            schedule_groups.append({
                                "kind": "project", "id": project_id, "omitted_item_count": 0,
                                "items": [{
                                    "item_id": item.get("item_id"),
                                    "priority": item.get("priority", 3),
                                    "omitted_requirement_count": 0,
                                    "requirements": [{
                                        "requirement_id": req.get("requirement_id"),
                                        "text": req.get("text") if type(req.get("text")) is str else "",
                                        "status": req.get("status"),
                                        "depends_on": req.get("depends_on", []),
                                        "depends_on_refs": req.get("depends_on_refs", []),
                                        "schedule_claim": req.get("schedule_claim"),
                                    } for req in item.get("requirements", [])],
                                } for item in source_items if type(item) is dict
                                    and item.get("scope") == {"kind": "project", "project_id": project_id}],
                            })
                        schedule_preview = build_schedule_preview(schedule_groups)
                        # Select the highest-priority ready item per distinct project,
                        # matching the workbench batch. Other same-project items remain
                        # queued; this picker grants no authorization and every launch
                        # still requires live-turn and per-operation confirmations.
                        picked = pick_distinct_project_schedule_batch(
                            schedule_preview, enabled=True, limit=len(schedule_candidates),
                        )
                        eligible = picked
                        eligible_ids = {(row["project_id"], row["item_id"], row["requirement_id"], row["priority"])
                                        for row in eligible}
                        requested_ids = {(row["project_id"], row["item_id"], row["requirement_id"], row["priority"])
                                         for row in schedule_candidates}
                        if not requested_ids <= eligible_ids or (len(schedule_candidates) > 1
                                                                  and eligible_ids != requested_ids):
                            raise ValueError("the complete authorized preview does not select these exact candidates")
                        if len(matches) != len(schedule_candidates) or any(
                                not any(candidate["project_id"] == match["project_id"]
                                        and candidate["item_id"] == match["item_id"]
                                        and candidate["requirement_id"] == match["requirement_id"]
                                        and candidate["priority"] == match["priority"]
                                        and match["requirement_status"] in {"queued", "pending"}
                                        for candidate in schedule_candidates)
                                for match in matches):
                            raise ValueError("candidate does not match one exact queued worker requirement")
                    except Exception:
                        return denied("SCHEDULE_BATCH_CANDIDATES_NOT_AUTHORIZED: a complete fresh preview or exact candidate match is unavailable; no worker dispatched.")

                # Derive stable task identities from exact trusted source lineage so a later
                # parent run can continue the same task without reusing worker/run credentials.
                from project_worker_host import ProjectWorkerHostRequest
                bound_requests = []
                for match in matches:
                    request = match["request"]
                    bound_requests.append(ProjectWorkerHostRequest(
                        project_id=request.project_id,
                        task_id=_project_worker_task_identity(self.session.conversation_id, match),
                        task=request.task,
                        read_targets=request.read_targets,
                        write_targets=request.write_targets,
                    ))
                    match["request"] = bound_requests[-1]

                try:
                    worker_batch_reservations = host.reserve_many(
                        self.session, bound_requests,
                        parent_run_id=run_id, turn_epoch=turn_epoch,
                        live_binding_check=live_binding_check,
                    )
                except Exception:
                    return denied("WORKER_IDENTITY_RESERVATION_FAILED: no work-record binding or worker dispatch occurred.")

                confirmation_rows = []
                task_bindings = []
                for match, reservation in zip(matches, worker_batch_reservations):
                    request = match["request"]
                    confirmation_rows.append({
                        "project_id": match["project_id"],
                        "source_session_id": match["source_session_id"],
                        "item_id": match["item_id"],
                        "item_title": match["item_title"],
                        "requirement_id": match["requirement_id"],
                        "requirement_text": match["requirement_text"],
                        "requirement_status": match["requirement_status"],
                        "task_input": request.task,
                        "read_targets": list(request.read_targets),
                        "write_targets": list(request.write_targets),
                        "task_id": reservation.task_id,
                        "worker_id": reservation.worker_id,
                        "worker_run_id": reservation.worker_run_id,
                        "parent_run_id": reservation.parent_run_id,
                        "turn_epoch": reservation.turn_epoch,
                        "reservation_id": reservation.reservation_id,
                    })
                    task_bindings.append(ExistingTaskBinding(
                        project_id=match["project_id"],
                        item_id=match["item_id"],
                        requirement_id=match["requirement_id"],
                        task_id=reservation.task_id,
                        task_input=request.task,
                        worker_id=reservation.worker_id,
                        run_id=reservation.worker_run_id,
                        source_item_digest=match["source_item_digest"],
                    ))
                batch_preview = json.dumps({
                    "matching_policy": "exact_text_only_initial_version",
                    "parent_run_id": run_id,
                    "turn_epoch": turn_epoch,
                    "tasks": confirmation_rows,
                    "record_effect": ("claim and start exactly the selected queued requirement in this same Session, then settle its actual worker receipt"
                                      if schedule_claim_requested else "bind existing records only; no project requirement is created or changed"),
                    **({"schedule_candidates": schedule_candidates} if schedule_claim_requested else {}),
                    "acceptance": "not_run; lifecycle remains unknown and not_verified",
                }, ensure_ascii=False, indent=2)
                batch_choice = confirm_record_gate(
                    batch_preview,
                    "PROJECT_WORKER_BATCH_BIND_CONFIRM\n将以下全部 worker 任务关联到现有项目 requirement 并继续派发？",
                )
                if batch_choice != "y":
                    return denied("WORK_RECORD_BATCH_BINDING_NOT_CONFIRMED: no binding or worker dispatch occurred.")
                if self.cancel_event.is_set() or live_binding_check(self.session, run_id, turn_epoch) is not True:
                    return denied("WORK_RECORD_BATCH_BINDING_STALE: parent run is no longer live; no worker dispatched.")

                batch_id = f"batch-{run_id}-{turn_epoch}-{uuid4().hex}"
                if schedule_claim_requested and len(matches) != len(schedule_candidates):
                    return denied("SCHEDULE_CANDIDATE_SOURCE_MISMATCH: selected candidates differ from the fresh exact source matches; no worker was dispatched.")
                cross_session_schedule_capabilities = {}
                if schedule_claim_requested:
                    from cross_session_schedule_write import authorize_cross_session_schedule_write
                    for match, reservation in zip(matches, worker_batch_reservations):
                        source = authorized_sources[match["project_id"]]
                        if source.store.session_id == self.session.conversation_id:
                            continue
                        try:
                            cross_session_schedule_capabilities[reservation.reservation_id] = authorize_cross_session_schedule_write(
                                source, item_id=match["item_id"], requirement_id=match["requirement_id"],
                                task=match["requirement_text"], request=match["request"],
                                reservation=reservation,
                                confirm_fn=lambda preview: confirm_record_gate(preview, "CROSS_SESSION_SCHEDULE_SOURCE_WRITE_CONFIRM"),
                                cancel_event=self.cancel_event, live_binding_check=live_binding_check,
                                parent_session=self.session,
                            )
                        except Exception:
                            return denied(
                                "SCHEDULE_CROSS_SESSION_SOURCE_WRITE_NOT_AUTHORIZED: every exact source revision needs a distinct explicit per-task confirmation; no worker was dispatched."
                            )
                binding_store = ConversationWorkRecordBindings(self.session)
                try:
                    worker_batch_bindings = binding_store.bind_existing_tasks(
                        batch_id=batch_id,
                        tasks=task_bindings,
                        authorized_sources=authorized_sources,
                    )
                except Exception as exc:
                    if "prior linked worker start is unresolved" in str(exc):
                        return denied(
                            "WORKER_START_UNRESOLVED: a prior linked worker has a durable start receipt but no "
                            "reliable terminal outcome. It may have completed writes or may still be running; "
                            "automatic recovery and re-execution are blocked. Inspect the project manually; "
                            "this tool has no safe process-ownership proof or automatic settlement path."
                        )
                    return denied(
                        "WORK_RECORD_BATCH_BINDING_FAILED: existing record or source lineage changed; "
                        "no worker was dispatched. Ask the user before retrying."
                    )
                if (len(worker_batch_bindings) != len(task_bindings)
                        or any(row.get("task_id") != reservation.task_id
                               or row.get("project_id") != match["project_id"]
                               or row.get("item_id") != match["item_id"]
                               or row.get("requirement_id") != match["requirement_id"]
                               or row.get("task_input") != match["request"].task
                               or row.get("requirement_text") != match["request"].task
                               or row.get("source_item_digest") != match["source_item_digest"]
                               or row.get("run_id") != reservation.worker_run_id
                               or row.get("worker_id") != reservation.worker_id
                               or row.get("source_session_id") != match["source_session_id"]
                               or row.get("authorization_id") != authorized_sources[match["project_id"]].authorization_id
                               for row, task, reservation, match in zip(
                                   worker_batch_bindings, task_bindings, worker_batch_reservations, matches))):
                    return denied(
                        "WORK_RECORD_BATCH_BINDING_CHANGED: the persisted binding did not match the confirmed "
                        "exact-text mapping; no worker was dispatched."
                    )
                linked_by_reservation = {
                    reservation.reservation_id: (row, request, reservation)
                    for row, request, reservation in zip(worker_batch_bindings, bound_requests, worker_batch_reservations)
                }
                if schedule_claim_requested:
                    from work_records import WorkRecordStore
                    linked_schedule_sources = {}
                    for row in worker_batch_bindings:
                        source = authorized_sources[row["project_id"]]
                        linked_schedule_sources[row["binding_id"]] = (
                            WorkRecordStore(self.session) if source.store.session_id == self.session.conversation_id
                            else source.store
                        )
                def begin_linked_worker(request, reservation):
                    entry = linked_by_reservation.get(reservation.reservation_id)
                    if (entry is None or entry[1] != request or entry[2] != reservation
                            or reservation.conversation_id != self.session.conversation_id
                            or reservation.parent_run_id != run_id or reservation.turn_epoch != turn_epoch
                            or self.cancel_event.is_set()
                            or live_binding_check(self.session, run_id, turn_epoch) is not True):
                        return False
                    row = entry[0]
                    capability = None
                    if schedule_claim_requested:
                        source_store = linked_schedule_sources.get(row["binding_id"])
                        source_session = getattr(source_store, "_session", None)
                        capability = cross_session_schedule_capabilities.get(reservation.reservation_id)
                        if capability is None:
                            # Same-session scheduling retains its existing local claim boundary.
                            if (source_store is None or source_session is None
                                    or source_session.conversation_id != self.session.conversation_id
                                    or Path(source_session.session_dir).resolve()
                                    != Path(self.session.session_dir).resolve()):
                                return False
                            try:
                                snapshot = source_store._read()
                                from work_records import _digest
                                live_item = source_store.get_item(row["item_id"])
                                if (_digest(live_item) != row["source_item_digest"]
                                        or live_item.get("scope") != {
                                            "kind": "project", "project_id": reservation.project_id,
                                        }):
                                    return False
                                claim = source_store.claim_scheduled_requirement(
                                    reservation.project_id, row["item_id"], row["requirement_id"],
                                    expected_revision=snapshot["revision"], owner_id=reservation.worker_id,
                                    reservation_id=reservation.reservation_id, parent_run_id=reservation.parent_run_id,
                                )
                                if claim.get("state") != "claimed" or claim.get("owner_id") != reservation.worker_id:
                                    return False
                                started_requirement = source_store.begin_claimed_schedule_run(
                                    reservation.project_id, row["item_id"], row["requirement_id"],
                                    run_id=reservation.worker_run_id, owner_id=reservation.worker_id,
                                    reservation_id=reservation.reservation_id, parent_run_id=reservation.parent_run_id,
                                    expected_requirement_text=row["requirement_text"],
                                )
                                if (started_requirement.get("current_run_id") != reservation.worker_run_id
                                        or started_requirement.get("status") != "in_progress"):
                                    return False
                                linked_schedule_claims[row["binding_id"]] = (source_store, row, request, reservation, None)
                            except Exception:
                                return False
                        else:
                            try:
                                from cross_session_schedule_write import claim_and_start_cross_session_schedule
                                started = claim_and_start_cross_session_schedule(
                                    capability, parent_session=self.session, cancel_event=self.cancel_event,
                                    live_binding_check=live_binding_check,
                                )
                                source_store = started["store"]
                                linked_schedule_claims[row["binding_id"]] = (
                                    source_store, row, request, reservation, capability,
                                )
                            except Exception:
                                return False
                    try:
                        binding_store.record_worker_start(
                            binding_id=row["binding_id"], worker_id=reservation.worker_id,
                            run_id=reservation.worker_run_id, reservation_id=reservation.reservation_id,
                            parent_run_id=reservation.parent_run_id, turn_epoch=reservation.turn_epoch,
                            project_id=reservation.project_id, task_id=reservation.task_id,
                        )
                    except Exception:
                        if capability is not None:
                            from cross_session_schedule_write import recover_cross_session_schedule_unknown
                            recover_cross_session_schedule_unknown(
                                capability, source_authorization=authorized_sources[request.project_id],
                            )
                        return False
                    return True
                worker_batch_start_fn = begin_linked_worker
                worker_batch_tracking_mode = "linked_existing"
                requests = bound_requests

        def confirm_scope(preview: str) -> str:
            return confirm_fn("项目 worker 范围确认：\n" + preview, False)

        def confirm_outbound(preview: str) -> str:
            return confirm_fn("项目 worker 即将向 0x567 gpt-6-luna 外发以下精确请求：\n" + preview, False)

        def confirm_write(preview: str, _allow_all: bool) -> str:
            return confirm_fn("项目 worker 文件写入确认：\n" + preview, False)

        # Only the one-worker path with a server-captured current WorkRecord run
        # can expose an exact host cancellation target. A batch or an unlinked
        # worker gets no inferred record identity and therefore no cancel route.
        def cancel_target_for_worker(request, reservation):
            from project_worker_host import ProjectWorkerCancelTarget
            bound = worker_record_binding
            if (bound is None or len(requests) != 1
                    or bound.execution.run_id != reservation.parent_run_id
                    or bound.execution.session_id != reservation.conversation_id
                    or bound.request != request):
                return None
            return ProjectWorkerCancelTarget(
                conversation_id=reservation.conversation_id,
                parent_run_id=reservation.parent_run_id,
                turn_epoch=reservation.turn_epoch,
                project_id=reservation.project_id,
                item_id=bound.execution.item_id,
                requirement_id=bound.execution.requirement_id,
                task_id=reservation.task_id,
                worker_id=reservation.worker_id,
                worker_run_id=reservation.worker_run_id,
                reservation_id=reservation.reservation_id,
            )

        def cancel_target_is_current(target, reservation):
            bound = worker_record_binding
            if (bound is None or target.conversation_id != self.session.conversation_id
                    or target.parent_run_id != run_id or target.turn_epoch != turn_epoch
                    or target.reservation_id != reservation.reservation_id
                    or bound.execution.run_id != reservation.parent_run_id
                    or bound.execution.item_id != target.item_id
                    or bound.execution.requirement_id != target.requirement_id
                    or bound.request.project_id != reservation.project_id
                    or bound.request.task_id != reservation.task_id
                    or self.cancel_event.is_set()
                    or live_binding_check(self.session, run_id, turn_epoch) is not True):
                return False
            try:
                bound_store, execution = self._project_worker_work_record_context
                if (bound_store is not store or execution != bound.execution
                        or bound_store._session is not self.session):
                    return False
                bound_store._validate_scope()
                item = bound_store.get_item(execution.item_id)
                if (type(item) is not dict or item.get("scope") != {
                        "kind": "project", "project_id": reservation.project_id,
                    }):
                    return False
                rows = [row for row in item.get("requirements", [])
                        if type(row) is dict and row.get("requirement_id") == execution.requirement_id]
                return (len(rows) == 1 and rows[0].get("text") == request.task
                        and rows[0].get("status") == "in_progress"
                        and rows[0].get("current_run_id") == execution.run_id
                        and execution.run_id == reservation.parent_run_id)
            except Exception:
                return False

        independent_pool = None
        independent_future = None
        if independent_spec is not None:
            from project_workers.project_worker_independent import run_independent_write_from_host
            independent_pool = self._worker_pool(max_workers=1, thread_name_prefix="agent-independent-write")
            independent_future = independent_pool.submit(
                run_independent_write_from_host,
                self.executor,
                worker_host=host,
                target_path=independent_spec["target_path"],
                content=independent_spec["content"],
                host_binding_check=lambda: live_binding_check(self.session, run_id, turn_epoch) is True,
                cancel_event=self.cancel_event,
            )
        # One replaceable, bounded activity snapshot per host transition. Never
        # include task text, paths, model output, or inferred completion status.
        progress_lock = threading.Lock()
        started_reservations: set[str] = set()
        returned_reservations: set[str] = set()
        progress_session_id = self.session.conversation_id
        progress_total = len(requests)
        progress_scope = (progress_session_id, run_id, turn_epoch)
        with self._project_worker_progress_lock:
            if self._project_worker_progress_scope != progress_scope:
                self._project_worker_progress_scope = progress_scope
                self._project_worker_progress_batch_seq = 0
            self._project_worker_progress_batch_seq += 1
            progress_batch_seq = self._project_worker_progress_batch_seq

        def report_worker_progress(phase, request, reservation):
            from project_worker_host import ProjectWorkerHostRequest, ProjectWorkerReservation
            if (phase not in {"started", "returned"}
                    or type(request) is not ProjectWorkerHostRequest
                    or type(reservation) is not ProjectWorkerReservation
                    or reservation.project_id != request.project_id
                    or reservation.task_id != request.task_id
                    or reservation.parent_run_id != run_id or reservation.turn_epoch != turn_epoch
                    or reservation.conversation_id != progress_session_id):
                return
            with progress_lock, self._project_worker_progress_lock:
                try:
                    if (self._project_worker_progress_scope != progress_scope
                            or self._project_worker_progress_batch_seq != progress_batch_seq
                            or self.cancel_event.is_set() or self.session.conversation_id != progress_session_id
                            or self._project_worker_live_binding != binding
                            or live_binding_check(self.session, run_id, turn_epoch) is not True):
                        return
                except Exception:
                    return
                identity = reservation.reservation_id
                if phase == "started":
                    if identity in started_reservations or len(started_reservations) >= progress_total:
                        return
                    started_reservations.add(identity)
                else:
                    if identity not in started_reservations or identity in returned_reservations:
                        return
                    returned_reservations.add(identity)
                project = request.project_id
                safe_project = project if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", project) else "项目"
                started = len(started_reservations)
                returned = len(returned_reservations)
                label = "已启动" if phase == "started" else "已返回"
                event: ProjectWorkerActivityEvent = {
                    "type": "activity.update", "run_id": run_id, "session_id": progress_session_id,
                    "activity_source": "project_workers", "batch_seq": progress_batch_seq, "phase": phase,
                    "project_id": safe_project, "started": started, "returned": returned,
                    "total": progress_total,
                    "text": f"项目 {safe_project} {label} · 已启动 {started}/{progress_total}，已返回 {returned}/{progress_total}",
                }
                self._emit_turn_event(dict(event))

        multi_project_start_lock = threading.Lock()
        multi_project_gate_checked = False

        from project_worker_execution import (
            _log_project_worker_batch_event, _project_worker_batch_time,
        )
        outer_batch_id = uuid4().hex
        outer_queued_at = _project_worker_batch_time()
        outer_batch_requests = tuple(requests)
        if multi_project_batch is not None:
            with self._multi_project_batch_lock:
                # Work-record binding may replace task IDs before reservation.
                multi_project_batch["requested"] = tuple(
                    (request.task_id, request.project_id) for request in requests
                )

        def log_outer_batch_phase(phase):
            """Record content-free queue and batch-authorization evidence."""
            phase_at = _project_worker_batch_time()
            for index, request in enumerate(outer_batch_requests):
                try:
                    _log_project_worker_batch_event(
                        phase, batch_id=outer_batch_id, project_id=request.project_id,
                        index=index, queued_at=outer_queued_at, at=phase_at,
                    )
                except Exception:
                    # Lifecycle telemetry must never change authorization or dispatch behavior.
                    pass

        outer_batch_ended_indexes = set()
        outer_batch_started_indexes = set()

        def log_outer_batch_start(request, reservation):
            """Record the host scheduler's admitted, durable worker-start boundary."""
            index = next((i for i, item in enumerate(outer_batch_requests)
                          if item.project_id == request.project_id and item.task_id == request.task_id), None)
            if index is None or index in outer_batch_started_indexes:
                return
            if (getattr(reservation, "project_id", None) != request.project_id
                    or getattr(reservation, "task_id", None) != request.task_id):
                return
            outer_batch_started_indexes.add(index)
            try:
                _log_project_worker_batch_event(
                    "started", batch_id=outer_batch_id, project_id=request.project_id,
                    index=index, queued_at=outer_queued_at, at=_project_worker_batch_time(),
                )
            except Exception:
                # Lifecycle telemetry must never change authorization or dispatch behavior.
                pass

        def log_outer_batch_end(index, status):
            """Log an outcome as soon as the Agent scheduler observes that project return."""
            if index in outer_batch_ended_indexes:
                return
            outer_batch_ended_indexes.add(index)
            request = outer_batch_requests[index]
            if status not in {"model_turn_finished", "blocked", "failed", "cancelled", "limit_reached"}:
                status = "failed"
            try:
                _log_project_worker_batch_event(
                    "ended", batch_id=outer_batch_id, project_id=request.project_id,
                    index=index, queued_at=outer_queued_at, at=_project_worker_batch_time(), status=status,
                )
            except Exception:
                # Lifecycle telemetry must never change authorization or dispatch behavior.
                pass

        def log_outer_batch_unended(status):
            for index in range(len(outer_batch_requests)):
                log_outer_batch_end(index, status)

        log_outer_batch_phase("queued")

        def before_project_worker_start(request, reservation):
            nonlocal multi_project_gate_checked
            if len({item.project_id for item in requests}) > 1:
                with multi_project_start_lock:
                    if not multi_project_gate_checked:
                        goal_rt = self._active_goal_runtime
                        if (goal_rt is not None and goal_rt.state is not None
                                and goal_rt.state.status == "active"):
                            try:
                                goal_rt.mark_multi_project_unverified(tuple(dict.fromkeys(
                                    item.project_id for item in requests
                                )))
                            except Exception:
                                # An active Goal must not execute without its durable gate.
                                return False
                        # No active Goal is a supported legacy path; only an active
                        # Goal makes persistence mandatory before worker execution.
                        multi_project_gate_checked = True
            if worker_batch_start_fn is not None:
                try:
                    if worker_batch_start_fn(request, reservation) is not True:
                        return False
                except Exception:
                    return False
            if multi_project_batch is not None:
                with self._multi_project_batch_lock:
                    multi_project_batch["started"].add(request.task_id)
            log_outer_batch_start(request, reservation)
            return True

        batch_authorization = None
        try:
            from project_worker_host import (
                _host_failure, _resolve_bound_project, project_worker_outcome_matches_reservation,
            )
            from worker_preflight_notice import format_worker_preflight_notice

            reservations = worker_batch_reservations
            if reservations is None:
                try:
                    reservations = host.reserve_many(
                        self.session, requests, parent_run_id=run_id, turn_epoch=turn_epoch,
                        live_binding_check=live_binding_check,
                    )
                except Exception:
                    reservations = None

            # Snapshot only the display basename of a host-validated project root.
            # A missing/invalid binding has no display name and must not fall back
            # to a logical ID, receipt, or local path in the user-facing notice.
            project_display_names = {}
            if reservations is not None and len(reservations) == len(requests):
                for request, reservation in zip(requests, reservations):
                    if (getattr(reservation, "project_id", None) != request.project_id
                            or getattr(reservation, "task_id", None) != request.task_id):
                        continue
                    try:
                        project_display_names[request.task_id] = _resolve_bound_project(
                            self.session.paths, request.project_id,
                        ).name
                    except Exception:
                        pass

            if requests and (reservations is None or len(reservations) != len(requests)):
                log_outer_batch_unended("blocked")
                return denied("PROJECT_WORKER_BATCH_RESERVATION_FAILED: the complete batch could not be bound; no worker was dispatched.")

            if (requests and reservations is not None
                    and len(reservations) == len(requests)):
                from project_worker_host import ProjectWorkerReservation
                if any(type(item) is not ProjectWorkerReservation for item in reservations):
                    log_outer_batch_unended("blocked")
                    return denied("PROJECT_WORKER_BATCH_AUTHORIZATION_INVALID: worker reservations are not trusted; no worker was dispatched.")
                try:
                    task_authorization_confirm_fn = self.task_authorization_confirm_fn
                    if callable(task_authorization_confirm_fn):
                        raw_task_authorization_confirm_fn = task_authorization_confirm_fn
                        task_authorization_confirm_fn = lambda *args, **kwargs: self._call_confirmation_without_goal_budget_time(
                            raw_task_authorization_confirm_fn, *args, **kwargs,
                        )
                    if not callable(task_authorization_confirm_fn):
                        log_outer_batch_unended("blocked")
                        return denied("PROJECT_WORKER_BATCH_AUTHORIZATION_UNAVAILABLE: task-scoped confirmation is unavailable; no worker was dispatched.")
                    batch_authorization = host.authorize_batch(
                        self.session, requests, reservations,
                        confirm_fn=task_authorization_confirm_fn,
                        cancel_event=self.cancel_event, parent_run_id=run_id,
                        turn_epoch=turn_epoch, live_binding_check=live_binding_check,
                    )
                except Exception:
                    batch_authorization = None
                if batch_authorization is None:
                    log_outer_batch_unended("blocked")
                    return denied(
                        "PROJECT_WORKER_BATCH_AUTHORIZATION_DENIED_OR_EXPIRED: the complete per-project scope and data disclosure "
                        "was not confirmed; no worker was dispatched. Existing independent work-record confirmation, if applicable, remains separate."
                    )
                log_outer_batch_phase("authorized")

            if reservations is None or len(reservations) != len(requests):
                # Preserve the host fallback without claiming an unverified
                # identity; this branch must not emit an early notice.
                outcomes = host.run_many(
                    self.session, requests,
                    scope_confirm_fn=confirm_scope,
                    outbound_request_confirm_fn=confirm_outbound,
                    write_confirm_fn=confirm_write,
                    cancel_event=self.cancel_event,
                    run_id=run_id,
                    turn_epoch=turn_epoch,
                    live_binding_check=live_binding_check,
                    reservations=worker_batch_reservations,
                    before_worker_start=before_project_worker_start,
                    on_worker_progress=report_worker_progress,
                )
            elif len(requests) == 1:
                outcomes = host.run_many(
                    self.session, requests,
                    scope_confirm_fn=confirm_scope,
                    outbound_request_confirm_fn=confirm_outbound,
                    write_confirm_fn=confirm_write,
                    cancel_event=self.cancel_event,
                    run_id=run_id,
                    turn_epoch=turn_epoch,
                    live_binding_check=live_binding_check,
                    reservations=reservations,
                    batch_authorization=batch_authorization,
                    before_worker_start=before_project_worker_start,
                    on_worker_progress=report_worker_progress,
                    cancel_target_for_worker=(cancel_target_for_worker if worker_record_binding is not None else None),
                    cancel_target_is_current=(cancel_target_is_current if worker_record_binding is not None else None),
                )
                if (len(outcomes) == 1
                        and project_worker_outcome_matches_reservation(reservations[0], outcomes[0])
                        and outcomes[0].status == "blocked" and outcomes[0].model_turn is None):
                    notice = format_worker_preflight_notice(
                        outcomes[0].error_code, project_display_names.get(outcomes[0].task_id),
                    )
                    if notice is not None:
                        try:
                            self._emit_turn_event({"type": "turn.notice", "level": "warn", "text": notice})
                        except Exception:
                            pass
            else:
                # The host batch API returns only after every worker completes.
                # Dispatch reserved singletons with the same two-worker cap and
                # one-active-worker-per-project rule so prestart failures can be
                # reported while unrelated siblings are still live.
                from concurrent.futures import FIRST_COMPLETED, wait
                outcomes_by_index = [None] * len(requests)
                pending_indexes = list(range(len(requests)))
                with self._worker_pool(max_workers=2, thread_name_prefix="agent-project-worker-dispatch") as dispatch_pool:
                    active_futures = {}
                    while pending_indexes or active_futures:
                        active_projects = {requests[idx].project_id for idx in active_futures.values()}
                        while len(active_futures) < 2:
                            eligible = next((idx for idx in pending_indexes
                                             if requests[idx].project_id not in active_projects), None)
                            if eligible is None:
                                break
                            pending_indexes.remove(eligible)
                            request = requests[eligible]
                            reservation = reservations[eligible]
                            try:
                                future = dispatch_pool.submit(
                                    host.run_many, self.session, [request],
                                    scope_confirm_fn=confirm_scope,
                                    outbound_request_confirm_fn=confirm_outbound,
                                    write_confirm_fn=confirm_write,
                                    cancel_event=self.cancel_event,
                                    run_id=run_id,
                                    turn_epoch=turn_epoch,
                                    live_binding_check=live_binding_check,
                                    reservations=(reservation,),
                                    batch_authorization=batch_authorization,
                                    before_worker_start=before_project_worker_start,
                                    on_worker_progress=report_worker_progress,
                                )
                            except Exception:
                                # This failure is outside the host boundary: preserve
                                # the reservation as blocked, but do not claim a host
                                # error code or discard outcomes from active siblings.
                                outcome = _host_failure(
                                    self.session, request, "agent_dispatch_pool_submit_failed",
                                    status="blocked", reservation=reservation,
                                )
                                outcomes_by_index[eligible] = outcome
                                log_outer_batch_end(eligible, outcome.status)
                                if project_worker_outcome_matches_reservation(reservation, outcome):
                                    notice = format_worker_preflight_notice(
                                        outcome.error_code, project_display_names.get(outcome.task_id),
                                    )
                                    if notice is not None:
                                        try:
                                            self._emit_turn_event({
                                                "type": "turn.notice", "level": "warn", "text": notice,
                                            })
                                        except Exception:
                                            # A notice sink failure must not drop settled siblings.
                                            pass
                                continue
                            active_futures[future] = eligible
                            active_projects.add(request.project_id)
                        if not active_futures:
                            break
                        completed, _ = wait(tuple(active_futures), return_when=FIRST_COMPLETED)
                        for future in completed:
                            index = active_futures.pop(future)
                            request = requests[index]
                            reservation = reservations[index]
                            try:
                                single_outcomes = future.result()
                                outcome = single_outcomes[0] if len(single_outcomes) == 1 else None
                            except Exception:
                                outcome = None
                            # Preserve absent or malformed host outcomes as unknown;
                            # fabricating a result here would let an unverified task
                            # bind to a real worker reservation.
                            outcomes_by_index[index] = outcome
                            log_outer_batch_end(index, getattr(outcome, "status", "failed"))
                            if (outcome is None or outcome.status != "blocked"
                                    or outcome.model_turn is not None
                                    or not project_worker_outcome_matches_reservation(reservation, outcome)):
                                continue
                            notice = format_worker_preflight_notice(
                                outcome.error_code, project_display_names.get(outcome.task_id),
                            )
                            if notice is not None:
                                try:
                                    self._emit_turn_event({
                                        "type": "turn.notice", "level": "warn", "text": notice,
                                    })
                                except Exception:
                                    # Reporting is best-effort; never retry a worker or
                                    # skip result persistence/card publication.
                                    pass
                outcomes = tuple(outcome for outcome in outcomes_by_index if outcome is not None)
            outcomes_by_identity = {
                (getattr(outcome, "project_id", None), getattr(outcome, "task_id", None)): outcome
                for outcome in outcomes
            }
            for index, request in enumerate(outer_batch_requests):
                outcome = outcomes_by_identity.get((request.project_id, request.task_id))
                log_outer_batch_end(index, getattr(outcome, "status", "failed"))
        except Exception as exc:
            log_outer_batch_unended("failed")
            if batch_authorization is not None:
                try:
                    host.revoke_batch_authorization(batch_authorization)
                except Exception:
                    pass
            independent_partial = None
            if independent_future is not None:
                try:
                    independent_partial = independent_future.result()
                except Exception as independent_exc:
                    independent_partial = {
                        "ok": False,
                        "status": "unknown",
                        "error_type": type(independent_exc).__name__,
                    }
            if independent_pool is not None:
                independent_pool.shutdown(wait=True, cancel_futures=True)
            details = {"project_worker_dispatch_status": "failed"}
            if independent_partial is not None:
                details["independent_write"] = (
                    independent_partial.to_dict()
                    if isinstance(independent_partial, ToolResult)
                    else independent_partial
                )
            return tool_fail(
                "run_project_workers", "worker_dispatch_failed",
                f"project worker host dispatch failed safely ({type(exc).__name__}); independent lane status is included when it was requested",
                details=details,
            )
        if batch_authorization is not None:
            host.revoke_batch_authorization(batch_authorization)
        independent_result = None
        if independent_future is not None:
            try:
                independent_result = independent_future.result()
            except Exception as exc:
                independent_result = None
                independent_error = f"independent writer failed safely ({type(exc).__name__})"
            else:
                independent_error = None
            finally:
                if independent_pool is not None:
                    independent_pool.shutdown(wait=True, cancel_futures=True)
        else:
            independent_error = None
        if worker_record_binding is not None:
            from project_workers.project_worker_work_record_settlement import project_worker_outcome_matches_binding
            if len(outcomes) == 1 and project_worker_outcome_matches_binding(worker_record_binding, outcomes[0]):
                self._project_worker_work_record_result = (worker_record_binding, outcomes[0])
                if requested_tests and callable(self.project_worker_verification_fn):
                    try:
                        self._project_worker_verification_result = self.project_worker_verification_fn(
                            host=host, session=self.session, store=store, binding=worker_record_binding,
                            outcome=outcomes[0], target=requested_tests[0], live_binding_check=live_binding_check)
                    except Exception:
                        self._project_worker_verification_result = None
            else:
                self._project_worker_work_record_result = None

        batch_binding_by_task = {}
        batch_reservation_by_task = {}
        batch_lifecycle_by_task = {}
        batch_verified_task_ids: set[str] = set()
        batch_verified_outcomes = None
        batch_unverified_worker_tasks = []
        batch_unexpected_outcome_count = 0
        batch_tracking_rows = (worker_batch_bindings if worker_batch_bindings is not None
                               else worker_batch_created_rows)
        if batch_tracking_rows is not None and worker_batch_reservations is not None:
            from project_worker_host import ProjectWorkerReservation
            batch_binding_by_task = {
                row["task_id"]: row for row in batch_tracking_rows
                if type(row) is dict and type(row.get("task_id")) is str
            }
            batch_reservation_by_task = {
                row.task_id: row for row in worker_batch_reservations
                if type(row) is ProjectWorkerReservation
            }
            verified_rows, unverified_rows, batch_unexpected_outcome_count = reconcile_project_worker_batch_outcomes(
                batch_tracking_rows, worker_batch_reservations, outcomes,
            )
            batch_verified_outcomes = tuple(outcome for _binding, _reservation, outcome in verified_rows)
            batch_unverified_worker_tasks = list(unverified_rows)
            for unknown in unverified_rows:
                lifecycle = "unknown_not_recorded"
                binding_row = batch_binding_by_task.get(unknown["task_id"])
                reservation = batch_reservation_by_task.get(unknown["task_id"])
                if (worker_batch_tracking_mode == "created_current_dialogue"
                        and binding_row is not None and reservation is not None
                        and binding_row.get("task_id") == reservation.task_id
                        and binding_row.get("project_id") == reservation.project_id
                        and binding_row.get("worker_id") == reservation.worker_id
                        and binding_row.get("run_id") == reservation.worker_run_id
                        and binding_row.get("item_id") == unknown["item_id"]
                        and binding_row.get("requirement_id") == unknown["requirement_id"]):
                    try:
                        recorded = _record_current_dialogue_worker_unknown(
                            worker_batch_created_store, session_id=self.session.conversation_id,
                            item_id=binding_row["item_id"], requirement_id=binding_row["requirement_id"],
                            reservation=reservation, reason=unknown["error_code"],
                        )
                        if recorded:
                            lifecycle = "unknown_recorded"
                    except Exception:
                        pass
                if (worker_batch_tracking_mode == "linked_existing"
                        and binding_row is not None and reservation is not None
                        and binding_row.get("task_id") == reservation.task_id
                        and binding_row.get("project_id") == reservation.project_id
                        and binding_row.get("worker_id") == reservation.worker_id
                        and binding_row.get("run_id") == reservation.worker_run_id):
                    try:
                        persisted = binding_store.get_binding(binding_row["binding_id"])
                        expected_start = {"reservation_id": reservation.reservation_id,
                                          "parent_run_id": reservation.parent_run_id,
                                          "turn_epoch": reservation.turn_epoch}
                        if persisted is not None and persisted.get("start_receipt") == expected_start:
                            binding_store.record_worker_lifecycle(
                                binding_id=binding_row["binding_id"], worker_id=reservation.worker_id,
                                run_id=reservation.worker_run_id, sequence=reservation.turn_epoch,
                                status="unknown", finish_reason="unknown",
                            )
                            lifecycle = "unknown_recorded"
                    except Exception:
                        pass
                unknown["record_lifecycle_status"] = lifecycle
                batch_lifecycle_by_task[unknown["task_id"]] = lifecycle
            for binding_row, reservation, outcome in verified_rows:
                batch_verified_task_ids.add(outcome.task_id)
                try:
                    if worker_batch_tracking_mode == "linked_existing":
                        persisted = binding_store.get_binding(binding_row["binding_id"])
                        expected_start = {"reservation_id": reservation.reservation_id,
                                          "parent_run_id": reservation.parent_run_id,
                                          "turn_epoch": reservation.turn_epoch}
                        if persisted is None or persisted.get("start_receipt") != expected_start:
                            raise ValueError("worker was not durably started")
                        read_available, read_attempts = _serialize_project_worker_read_attempts(outcome.model_turn)
                        binding_store.record_worker_lifecycle(
                            binding_id=binding_row["binding_id"], worker_id=reservation.worker_id,
                            run_id=reservation.worker_run_id, sequence=reservation.turn_epoch,
                            status=outcome.status, finish_reason=_worker_lifecycle_finish_reason(outcome.status),
                            read_attempts_available=read_available, read_attempts=read_attempts,
                        )
                    elif worker_batch_tracking_mode == "created_current_dialogue":
                        batch_lifecycle_by_task[outcome.task_id] = _record_current_dialogue_worker_lifecycle(
                            worker_batch_created_store, session_id=self.session.conversation_id,
                            item_id=binding_row["item_id"], requirement_id=binding_row["requirement_id"],
                            outcome=outcome, reservation=reservation,
                            expected_requirement_text=binding_row["task_input"],
                        )
                    else:
                        raise ValueError("worker tracking mode is unavailable")
                    if worker_batch_tracking_mode != "created_current_dialogue":
                        batch_lifecycle_by_task[outcome.task_id] = "unknown_recorded"
                    schedule_claim = linked_schedule_claims.get(binding_row.get("binding_id"))
                    if schedule_claim is not None:
                        source_store, _claim_row, claim_request, claim_reservation, cross_capability = schedule_claim
                        if cross_capability is not None:
                            from cross_session_schedule_write import (
                                recover_cross_session_schedule_unknown, settle_cross_session_schedule,
                            )
                            settlement = settle_cross_session_schedule(
                                source_store, capability=cross_capability,
                                source_authorization=authorized_sources[claim_request.project_id],
                                outcome=outcome, sequence=claim_reservation.turn_epoch,
                            )
                            if settlement.status != "recorded":
                                recover_cross_session_schedule_unknown(
                                    cross_capability, source_authorization=authorized_sources[claim_request.project_id],
                                )
                        else:
                            from project_workers.project_worker_work_record_settlement import (
                                ProjectWorkerWorkRecordBinding, settle_project_worker_work_record,
                            )
                            from record_flow.work_record_settlement import BoundExecution
                            settlement = settle_project_worker_work_record(
                                source_store,
                                ProjectWorkerWorkRecordBinding(
                                    BoundExecution(self.session.conversation_id, binding_row["item_id"],
                                                   binding_row["requirement_id"], claim_reservation.worker_run_id,
                                                   reservation_id=claim_reservation.reservation_id,
                                                   parent_run_id=claim_reservation.parent_run_id),
                                    claim_request, reservation=claim_reservation,
                                ),
                                outcome, sequence=claim_reservation.turn_epoch,
                            )
                        if settlement.status not in {"recorded", "rejected"}:
                            batch_lifecycle_by_task[outcome.task_id] = "unknown_not_recorded"
                except Exception:
                    batch_lifecycle_by_task[outcome.task_id] = "unknown_not_recorded"
        linked_copy_status = "not_applicable"
        if worker_batch_tracking_mode == "linked_existing":
            linked_copy_status = "not_created"
            selected_rows = [row for row in (batch_tracking_rows or [])
                             if batch_lifecycle_by_task.get(row["task_id"]) in {"unknown_recorded", "blocked_recorded"}]
            def copy_binding_current():
                try:
                    return (not self.cancel_event.is_set()
                            and live_binding_check(self.session, run_id, turn_epoch) is True)
                except Exception:
                    return False
            if selected_rows and copy_binding_current():
                try:
                    copy_sources = {row["project_id"]: authorized_sources[row["project_id"]] for row in selected_rows}
                    proposal = binding_store.prepare_item_copies(
                        binding_ids=[row["binding_id"] for row in selected_rows], authorized_sources=copy_sources,
                    )
                    preview = json.dumps({"items": proposal}, ensure_ascii=False, indent=2)
                    if len(preview.encode("utf-8")) > 65536:
                        raise ValueError("copy confirmation exceeds safe bound")
                    choice = confirm_record_gate(
                        preview,
                        "LINKED_WORK_ITEM_COPY_CONFIRM\n"
                        "\u662f\u5426\u5c06\u4ee5\u4e0b\u5df2\u5217\u51fa\u7684\u6765\u6e90\u5355\u4e2a\u4e8b\u9879\u53ca\u5173\u8054\u8981\u6c42\u5b57\u6bb5\u3001\u5bbf\u4e3b\u56de\u5408\u4e8b\u5b9e\u590d\u5236\u5e76\u4fdd\u5b58\u5230\u5f53\u524d\u4f1a\u8bdd\uff1f\n"
                        "\u8fd9\u4e0d\u662f\u5b8c\u6574\u9879\u76ee\u5feb\u7167\uff1b\u5c06\u6301\u4e45\u4fdd\u7559\u4ee5\u4fbf\u672a\u6765\u91cd\u8fde\u5c55\u793a\uff08\u5c55\u793a\u5c1a\u672a\u63a5\u5165\uff09\uff1b\u4e0d\u6388\u6743\u5199\u5165\u6765\u6e90\u6216\u672a\u6765\u91cd\u8bfb\u6765\u6e90\uff1b\u4e0d\u91cd\u65b0\u6267\u884c\u3002\u4ec5\u4fdd\u5b58\u5f85\u53d1\u5e03\u610f\u56fe\uff0c\u5c1a\u672a\u53d1\u9001\u5de5\u4f5c\u5361\u3002",
                    )
                    if choice == "y" and copy_binding_current():
                        binding_store.commit_confirmed_item_copies(
                            proposed=proposal, authorized_sources=copy_sources, is_current=copy_binding_current,
                        )
                        linked_copy_status = "saved_pending_not_published"
                    else:
                        linked_copy_status = "not_authorized"
                except Exception:
                    linked_copy_status = "not_confirmed_unavailable_or_stale"
            # The broader project-session copy is one exact all-or-none choice
            # across all distinct source projects in this worker batch.
            project_session_copy_saved = []
            project_ids = sorted({row["project_id"] for row in selected_rows})
            if selected_rows and copy_binding_current() and len(project_ids) > 1:
                try:
                    from multi_project_work_records import _read_project_sessions
                    entries = []
                    for project_id in project_ids:
                        project_rows = [row for row in selected_rows if row["project_id"] == project_id]
                        entries.append({
                            "project_id": project_id,
                            "binding_ids": [row["binding_id"] for row in project_rows],
                            "source": authorized_sources[project_id],
                        })

                    def project_copy_batch_current():
                        try:
                            current = _read_project_sessions(self.session.paths)
                            return (copy_binding_current()
                                    and all(current.get(entry["project_id"]) == entry["source"].store.session_id
                                            for entry in entries))
                        except Exception:
                            return False

                    if project_copy_batch_current():
                        proposal = binding_store.prepare_project_session_copies_batch(entries=entries)
                        preview = json.dumps(proposal, ensure_ascii=False, indent=2)
                        choice = confirm_record_gate(
                            preview,
                            "LINKED_PROJECT_SESSION_COPY_BATCH_CONFIRM\n"
                            "是否一次性复制并持久保存下列全部项目来源 Session 的已列出事项、要求、状态及宿主生命周期事实？\n"
                            "批准 = 仅批准此页完整列出的全部来源和内容范围；拒绝/取消 = 不保存其中任何新副本。\n"
                            "这不是项目全部历史；不会授权读取或外发未列出的数据、写入来源项目、后续重读来源或重新执行。"
                            "仅保存待发布意图；不代表已发布、操作完成或验证通过。",
                        )
                        if choice == "y" and project_copy_batch_current():
                            binding_store.prepare_project_session_copies_batch(
                                entries=entries, expected=proposal,
                                is_current=project_copy_batch_current, commit=True,
                            )
                            project_session_copy_saved = project_ids
                        else:
                            linked_copy_status = "not_authorized"
                except Exception:
                    if copy_binding_current():
                        self._emit_turn_event({"type": "turn.notice", "level": "warn",
                                               "text": "多项目来源 Session 副本未能作为完整批次安全确认或保存；未将其标记为已确认。"})
            elif selected_rows and copy_binding_current():
                # Keep the established single-project confirmation wording and path.
                project_id = project_ids[0]
                try:
                    project_rows = [row for row in selected_rows if row["project_id"] == project_id]
                    source = authorized_sources[project_id]

                    def project_copy_current():
                        try:
                            from multi_project_work_records import _read_project_sessions
                            return (copy_binding_current()
                                    and _read_project_sessions(self.session.paths).get(project_id) == source.store.session_id)
                        except Exception:
                            return False

                    if project_copy_current():
                        ids = [row["binding_id"] for row in project_rows]
                        proposal = binding_store.prepare_project_session_copy(
                            project_id=project_id, binding_ids=ids, source=source)
                        preview = json.dumps(proposal, ensure_ascii=False, indent=2)
                        choice = confirm_record_gate(preview,
                            "LINKED_PROJECT_SESSION_COPY_CONFIRM\n"
                            "是否复制并持久保存以下指定来源 Session 的当前项目事项、要求及状态与宿主生命周期到当前会话？\n"
                            "这并非整个项目的全部历史；仅代表已授权的指定来源 Session，不保证该 Session 仍是项目当前映射。"
                            "复制后可重连保留，不授权写来源或未来重读来源，不重新执行。仅保存待发布意图，尚未发布；"
                            "宿主返回不代表操作成功或验证通过。"
                        )
                        if choice == "y" and project_copy_current():
                            binding_store.prepare_project_session_copy(
                                project_id=project_id, binding_ids=ids, source=source,
                                expected=proposal, is_current=project_copy_current, commit=True,
                            )
                            project_session_copy_saved.append(project_id)
                except Exception:
                    if copy_binding_current():
                        self._emit_turn_event({"type": "turn.notice", "level": "warn", "text": "来源 Session 项目副本未能安全确认或保存；未将其标记为已确认。"})
            if project_session_copy_saved and copy_binding_current():
                self._emit_turn_event({"type": "turn.notice", "level": "info", "text": "已保存经确认的来源 Session 项目记录副本；这是待发布投影，不表示操作完成或验证通过。"})
            if copy_binding_current():
                notice = ("已保存经确认的事项副本和待发布意图；事项卡片尚未发布。"
                          if linked_copy_status == "saved_pending_not_published"
                          else "未确认保存单个事项副本；未创建事项卡片。")
                self._emit_turn_event({"type": "turn.notice", "level": "info", "text": notice})
        rows = []
        reportable_outcomes = batch_verified_outcomes if batch_tracking_rows is not None else outcomes
        for outcome in reportable_outcomes:
            model_turn = outcome.model_turn
            try:
                read_attempts_available, read_attempts = _serialize_project_worker_read_attempts(model_turn)
            except Exception:
                # Evidence is observational only; malformed worker metadata must not
                # alter the outcome or trigger another execution attempt.
                read_attempts_available, read_attempts = False, []
            try:
                scope_error_available, scope_error_detail = _serialize_project_worker_scope_error(model_turn)
            except Exception:
                scope_error_available, scope_error_detail = False, None
            record_binding_status = "not_linked"
            if worker_record_binding is not None:
                from project_workers.project_worker_work_record_settlement import project_worker_outcome_matches_binding
                record_binding_status = (
                    "confirmed" if len(outcomes) == 1
                    and project_worker_outcome_matches_binding(worker_record_binding, outcome)
                    else "mismatch"
                )
            batch_binding = batch_binding_by_task.get(outcome.task_id)
            batch_reservation = batch_reservation_by_task.get(outcome.task_id)
            if batch_tracking_rows is not None:
                record_binding_status = (
                    ("confirmed" if worker_batch_tracking_mode == "linked_existing"
                     else "created_current_dialogue")
                    if outcome.task_id in batch_verified_task_ids
                    and batch_binding is not None and batch_reservation is not None
                    else "mismatch"
                )
            model_error_code = None
            model_error_type = None
            model_error_message = None
            if model_turn is not None:
                model_error_code = getattr(model_turn, "error_code", None)
                model_error_type = getattr(model_turn, "error_type", None)
                model_error_message = getattr(model_turn, "error_message", None)
            rows.append({
                "worker_id": outcome.worker_id,
                "run_id": outcome.run_id,
                "parent_run_id": getattr(outcome, "parent_run_id", outcome.run_id),
                "worker_run_id": getattr(outcome, "worker_run_id", ""),
                "reservation_id": getattr(outcome, "reservation_id", ""),
                "turn_epoch": outcome.turn_epoch,
                "conversation_id": outcome.conversation_id,
                "project_id": outcome.project_id,
                "task_id": outcome.task_id,
                "status": outcome.status,
                "model_turn_status": model_turn.status if model_turn is not None else None,
                "model_summary": model_turn.final_text if model_turn is not None else "",
                "requests": model_turn.requests if model_turn is not None else 0,
                "writes": [
                    {"path": receipt.path, "status": receipt.status,
                     "verification": receipt.verification, "error_code": receipt.error_code}
                    for receipt in (model_turn.writes if model_turn is not None else ())
                ],
                "read_attempts_available": read_attempts_available,
                "read_attempts": read_attempts,
                "scope_error_available": scope_error_available,
                "scope_error_detail": scope_error_detail,
                "acceptance_status": outcome.acceptance_status,
                "acceptance_evidence": list(outcome.acceptance_evidence),
                "record_binding_status": record_binding_status,
                "record_lifecycle_status": batch_lifecycle_by_task.get(outcome.task_id, "not_applicable"),
                "record_binding_id": batch_binding.get("binding_id") if batch_binding is not None else None,
                "record_item_id": batch_binding.get("item_id") if worker_batch_tracking_mode == "created_current_dialogue" and batch_binding is not None else None,
                "record_requirement_id": batch_binding.get("requirement_id") if worker_batch_tracking_mode == "created_current_dialogue" and batch_binding is not None else None,
                "record_tracking_mode": worker_batch_tracking_mode or ("unlinked" if worker_batch_unlinked else "not_linked"),
                "error_code": outcome.error_code,
                "model_error_code": model_error_code,
                "model_error_type": model_error_type,
                "model_error_message": model_error_message,
            })
        try:
            from worker_outcome_user_copy import format_worker_batch_failure_notice
            # Preflight failures use the validated display-name notice above. Replaying
            # them here would expose logical IDs and raw host codes, even for unnamed roots.
            failure_notice = format_worker_batch_failure_notice([
                row for row in rows if row["model_turn_status"] is not None
            ])
            if failure_notice:
                self._emit_turn_event({"type": "turn.notice", "level": "warn", "text": failure_notice})
        except Exception:
            pass
        if worker_batch_tracking_mode == "created_current_dialogue" and batch_tracking_rows is not None:
            recorded_projects = tuple(sorted({
                row["project_id"] for row in rows
                if row.get("record_tracking_mode") == "created_current_dialogue"
                and row.get("record_lifecycle_status") in {"unknown_recorded", "blocked_recorded"}
                and type(row.get("project_id")) is str
            }))
            item_ids = tuple(sorted({
                row["record_item_id"] for row in rows
                if row.get("record_tracking_mode") == "created_current_dialogue"
                and row.get("record_lifecycle_status") in {"unknown_recorded", "blocked_recorded"}
                and type(row.get("record_item_id")) is str
            }))
            if recorded_projects and item_ids and len(item_ids) == 1:
                from current_dialogue_project_card_chat import worker_batch_should_defer_project_cards_to_chat

                self._current_dialogue_project_card_candidates.append({
                    "session_id": self.session.conversation_id,
                    "parent_run_id": run_id,
                    "turn_epoch": turn_epoch,
                    "item_id": item_ids[0],
                    "project_ids": recorded_projects,
                    "defer_chat_surface": worker_batch_should_defer_project_cards_to_chat(rows),
                })

        if independent_error is not None:
            return tool_fail(
                "run_project_workers", "independent_write_failed",
                independent_error,
                details={"workers": rows, "independent_write_status": "unknown"},
            )
        if independent_result is not None and not independent_result.ok:
            error = independent_result.error
            return tool_fail(
                "run_project_workers",
                error.code if error is not None else "independent_write_failed",
                error.message if error is not None else "independent file write did not complete",
                details={"workers": rows, "independent_write": independent_result.to_dict()},
            )
        return tool_ok("run_project_workers", {
            "status": "worker_turns_partial_unknown" if batch_unverified_worker_tasks or batch_unexpected_outcome_count else "worker_turns_returned",
            "acceptance_status": "not_run",
            "linked_item_copy_status": linked_copy_status,
            "independent_write": independent_result.to_dict() if independent_result is not None else None,
            "work_record_binding_status": (
                ("confirmed" if worker_batch_tracking_mode == "linked_existing"
                 else "created_current_dialogue") if batch_tracking_rows is not None
                and len(rows) == len(batch_tracking_rows)
                and all(row["record_binding_status"] == (
                    "confirmed" if worker_batch_tracking_mode == "linked_existing" else "created_current_dialogue"
                ) for row in rows)
                else "confirmed" if worker_record_binding is not None and len(rows) == 1
                and rows[0]["record_binding_status"] == "confirmed"
                else "mismatch" if worker_record_binding is not None or batch_tracking_rows is not None
                else "not_linked"
            ),
            "workers": rows,
            "unverified_worker_tasks": batch_unverified_worker_tasks,
            "unexpected_worker_outcome_count": batch_unexpected_outcome_count,
        })
