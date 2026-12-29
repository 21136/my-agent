"""Worker task identity, record linkage, durable settlement and outcome reconciliation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from session import Session


class _ProjectWorkerRecordMatchError(ValueError):
    def __init__(self, reason: str, *, project_id: str, task: str) -> None:
        self.reason = reason
        self.project_id = project_id
        self.task = task
        super().__init__(reason)


def _match_project_worker_tasks_to_existing_requirements(requests, authorized_sources):
    """Select only one exact-text requirement from each authorized project source."""
    from work_records import _digest
    matches = []
    assigned_records: set[tuple[str, str, str]] = set()
    for request in requests:
        source = authorized_sources.get(request.project_id)
        if source is None or source.project_id != request.project_id:
            raise PermissionError("authorized project work-record source is unavailable")
        store = source.store
        store.validate_scope()
        if store.project_id != request.project_id:
            raise PermissionError("authorized source project binding changed")
        items = store.list_items()
        store.validate_scope()
        candidates = []
        for item in items:
            if type(item) is not dict or type(item.get("scope")) is not dict:
                continue
            scope = item["scope"]
            if scope.get("kind") != "project" or scope.get("project_id") != request.project_id:
                continue
            requirements = item.get("requirements")
            if type(requirements) is not list:
                continue
            for requirement in requirements:
                if (type(requirement) is dict and type(requirement.get("text")) is str
                        and requirement["text"] == request.task
                        and type(item.get("item_id")) is str
                        and type(requirement.get("requirement_id")) is str):
                    candidates.append((item, requirement))
        if not candidates:
            raise _ProjectWorkerRecordMatchError(
                "missing_exact_requirement", project_id=request.project_id, task=request.task,
            )
        if len(candidates) != 1:
            raise _ProjectWorkerRecordMatchError(
                "ambiguous_exact_requirement", project_id=request.project_id, task=request.task,
            )
        item, requirement = candidates[0]
        record_key = (request.project_id, item["item_id"], requirement["requirement_id"])
        if record_key in assigned_records:
            raise _ProjectWorkerRecordMatchError(
                "requirement_reused_in_batch", project_id=request.project_id, task=request.task,
            )
        assigned_records.add(record_key)
        matches.append({
            "request": request,
            "project_id": request.project_id,
            "source_session_id": store.session_id,
            "item_id": item["item_id"],
            "item_title": item.get("title", ""),
            "source_item_digest": _digest(item),
            "requirement_id": requirement["requirement_id"],
            "requirement_text": requirement["text"],
            "requirement_status": requirement.get("status", "unknown"),
            "priority": item.get("priority", 3),
        })
    return matches


def _authorized_skill_ids_from_task(task: dict[str, Any], skills_root) -> tuple[str, ...]:
    from skill_runtime import normalize_host_authorized_skill_ids

    return normalize_host_authorized_skill_ids(skills_root, task.get("authorized_skill_ids"))


def _project_worker_task_identity(conversation_id: str, match: dict[str, Any]) -> str:
    raw = "\0".join((
        conversation_id, match["project_id"], match["source_session_id"],
        match["item_id"], match["requirement_id"], match["requirement_text"],
    ))
    return "task-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _worker_lifecycle_finish_reason(status: str) -> str:
    return {
        "failed": "error", "cancelled": "cancelled", "limit_reached": "timeout",
    }.get(status, "unknown")


class _CurrentDialogueWorkerRecordWriteError(RuntimeError):
    def __init__(
        self, *, item_id: str | None, persisted_task_count: int,
        task_count: int, cancelled: bool = False, uncertain: bool = False,
    ) -> None:
        self.item_id = item_id
        self.persisted_task_count = persisted_task_count
        self.task_count = task_count
        self.cancelled = cancelled
        self.uncertain = uncertain
        super().__init__("current dialogue worker record batch was not fully persisted")


def _latest_current_user_request(session: Session) -> str | None:
    for message in reversed(getattr(session, "messages", [])):
        if type(message) is dict and message.get("role") == "user":
            content = message.get("content")
            return content if type(content) is str and content.strip() else None
    return None


def _requests_independent_current_dialogue_worker_record(session: Session) -> bool:
    """Honor an explicit request to create worker records in this dialogue, not source projects."""
    request = _latest_current_user_request(session)
    if request is None:
        return False
    normalized = re.sub(r"\s+", "", request).lower()
    if any(marker in normalized for marker in ("不要创建", "不创建", "无需创建", "不要新建", "不新建")):
        return False
    return (
        "工作记录" in normalized
        and any(marker in normalized for marker in ("创建", "新建", "记录到"))
        and any(marker in normalized for marker in ("独立", "当前对话"))
    )


def _independent_target_is_explicit_in_current_request(session: Session, target_path: str) -> bool:
    """Require a literal path and positive write intent without global negation guesses."""
    if type(target_path) is not str or not target_path.strip() or len(target_path) > 2048:
        return False
    request = _latest_current_user_request(session)
    if request is None or len(request) > 24_000:
        return False
    target = target_path.strip()
    target_start = request.find(target)
    if target_start < 0:
        return False
    target_end = target_start + len(target)

    action = re.compile(
        r"写入|修改|更改|编辑|更新|覆盖|重写|改|动|创建(?:文件)?|保存到|write(?:\s+to)?|edit|modify|update|overwrite|create(?:\s+file)?|save(?:\s+to)?",
        re.IGNORECASE,
    )
    negator_before_action = re.compile(
        r"(?:\b(?:do\s+not|don't|dont|never|cannot|can't|must\s+not|should\s+not|not\s+to)\b|"
        r"(?:\u4e0d(?:\u8981|\u60f3|\u613f|\u5fc5|\u7528|\u9700\u8981|\u5e94(?:\u8be5)?|\u8be5|\u80fd|\u53ef\u4ee5|\u8bb8|\u51c6|\u5f97|\u5b9c)?|"
        r"\u7981\u6b62|\u4e25\u7981|\u8bf7\u52ff|\u52ff|\u5343\u4e07\u522b|\u8bf7\u522b|"
        r"(?<!\u5206)(?<!\u7279)\u522b))\s*(?:(?:\u518d|\u7ee7\u7eed|\u53bb)\s*)?$",
        re.IGNORECASE,
    )

    def is_negated(match: re.Match[str]) -> bool:
        return bool(negator_before_action.search(request[max(0, match.start() - 40):match.start()]))

    actions = list(action.finditer(request))
    delimiters = list(re.finditer(r"[\r\n。！？!?；;，,]", request))
    clause_start = max((match.end() for match in delimiters if match.end() <= target_start), default=0)
    clause_end = min((match.start() for match in delimiters if match.start() >= target_end), default=len(request))
    target_clause_actions = [
        match for match in actions if match.start() >= clause_start and match.end() <= clause_end
    ]
    # Require positive write intent in the target's own clause; an unrelated
    # edit elsewhere in the message cannot authorize this path.
    if not any(not is_negated(match) for match in target_clause_actions):
        return False

    prior_actions = [match for match in target_clause_actions if match.end() <= target_start]
    if prior_actions:
        nearest = prior_actions[-1]
        bridge = request[nearest.end():target_start]
        if is_negated(nearest) and re.fullmatch(
            r"[\s:：]*(?:(?:to|on|at)\s+)?(?:(?:\u8fd9\u4e2a|\u8be5|\u6b64|\u76ee\u6807)?"
            r"(?:\u7b80\u5386|\u6587\u4ef6|\u8def\u5f84|\u6587\u6863))*[\s:：]*",
            bridge, re.IGNORECASE,
        ):
            return False

    following_actions = [match for match in target_clause_actions if match.start() >= target_end]
    if following_actions:
        nearest = following_actions[0]
        bridge = request[target_end:nearest.start()]
        if is_negated(nearest) and re.fullmatch(r"[\s:：-]*", bridge):
            return False

    # A bare negative continuation immediately after the named path refers to
    # that target unless it names a different object ("other files").
    later_actions = [match for match in actions if match.start() >= target_end]
    if later_actions:
        nearest = later_actions[0]
        bridge = request[target_end:nearest.start()]
        if is_negated(nearest) and re.fullmatch(r"[\s,，:：。.!?！？-]*", bridge):
            tail = request[nearest.end():nearest.end() + 40]
            if not re.match(r"\s*(?:other\b|\u5176\u4ed6|\u5176\u4ed6\u6587\u4ef6)", tail, re.IGNORECASE):
                return False

    return True


def _create_current_dialogue_worker_records(
    session: Session, original_request: str, requests,
    *, parent_run_id: str, turn_epoch: int,
    continue_check: Callable[[], bool] | None = None,
):
    """Create one independent current-dialogue item plus project-tagged task requirements."""
    from work_records import WorkRecordStore
    from project_worker_host import ProjectWorkerHostRequest

    if type(original_request) is not str or not original_request.strip() or len(original_request) > 24_000:
        raise ValueError("original request is missing or outside the bounded record size")
    normalized_tasks = []
    for request in requests:
        task_text = request.task.strip()
        if not task_text:
            raise ValueError("worker task is empty")
        normalized_tasks.append({
            "project_id": request.project_id, "task": task_text,
            "read_targets": list(request.read_targets), "write_targets": list(request.write_targets),
        })
    batch_payload = {
        "conversation_id": session.conversation_id,
        "parent_run_id": parent_run_id,
        "turn_epoch": turn_epoch,
        "original_request": original_request,
        "tasks": normalized_tasks,
    }
    batch_digest = hashlib.sha256(
        json.dumps(batch_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    store = WorkRecordStore(session)
    if callable(continue_check) and continue_check() is not True:
        raise _CurrentDialogueWorkerRecordWriteError(
            item_id=None, persisted_task_count=0, task_count=len(requests), cancelled=True,
        )
    original_key = f"worker-batch-original:{batch_digest}"
    original_event_id = f"worker-batch-original-{batch_digest}"

    def find_event(key: str):
        for item in store.list_items():
            for event in item.get("history", []):
                if type(event) is dict and event.get("idempotency_key") == key:
                    return item, event
        return None, None

    try:
        created_item_result = store.create_item_with_requirement(
            title="多项目任务批次",
            scope={"kind": "independent"},
            requirement=original_request,
            event_id=original_event_id,
            idempotency_key=original_key,
            return_commit_status=True,
        )
        item = created_item_result[0]
    except Exception:
        try:
            item, _event = find_event(original_key)
        except Exception:
            raise _CurrentDialogueWorkerRecordWriteError(
                item_id=None, persisted_task_count=0, task_count=len(requests), uncertain=True,
            ) from None
        if item is None:
            raise _CurrentDialogueWorkerRecordWriteError(
                item_id=None, persisted_task_count=0, task_count=len(requests),
            ) from None
    item_id = item.get("item_id") if type(item) is dict else None
    original_event = next((row for row in item.get("history", [])
                           if type(row) is dict and row.get("idempotency_key") == original_key), None)
    original_requirement_id = (original_event.get("payload", {}).get("requirement_id")
                               if type(original_event) is dict else None)
    if type(item_id) is not str or not item_id or type(original_requirement_id) is not str:
        raise _CurrentDialogueWorkerRecordWriteError(
            item_id=item_id if type(item_id) is str else None,
            persisted_task_count=0, task_count=len(requests),
        )

    task_rows = []
    bound_requests = []
    for index, (request, task) in enumerate(zip(requests, normalized_tasks)):
        if callable(continue_check) and continue_check() is not True:
            raise _CurrentDialogueWorkerRecordWriteError(
                item_id=item_id, persisted_task_count=len(task_rows),
                task_count=len(requests), cancelled=True,
            )
        key = f"worker-batch-task:{batch_digest}:{index}"
        event_id = f"worker-batch-task-{batch_digest}-{index}"
        try:
            added = store.add_requirement(
                item_id, task["task"], event_id=event_id,
                source_ref={"kind": "project", "id": task["project_id"]},
                idempotency_key=key,
                return_commit_status=True,
            )
            requirement = added[0]
        except Exception:
            try:
                latest_item, event = find_event(key)
            except Exception:
                raise _CurrentDialogueWorkerRecordWriteError(
                    item_id=item_id, persisted_task_count=len(task_rows),
                    task_count=len(requests), uncertain=True,
                ) from None
            requirement_id = (event.get("payload", {}).get("requirement_id")
                              if type(event) is dict else None)
            requirement = next((row for row in latest_item.get("requirements", [])
                                if type(row) is dict and row.get("requirement_id") == requirement_id), None) if latest_item else None
        if (type(requirement) is not dict or requirement.get("text") != task["task"]
                or requirement.get("source_ref") != {"kind": "project", "id": task["project_id"]}):
            raise _CurrentDialogueWorkerRecordWriteError(
                item_id=item_id, persisted_task_count=len(task_rows), task_count=len(requests),
            )
        requirement_id = requirement.get("requirement_id")
        if type(requirement_id) is not str or not requirement_id:
            raise _CurrentDialogueWorkerRecordWriteError(
                item_id=item_id, persisted_task_count=len(task_rows), task_count=len(requests),
            )
        task_id = "task-" + hashlib.sha256(
            "\0".join((session.conversation_id, item_id, requirement_id, task["project_id"])).encode("utf-8")
        ).hexdigest()
        skill_ids = _authorized_skill_ids_from_task(task, session.paths.evolve / "skills")
        bound_request = ProjectWorkerHostRequest(
            project_id=task["project_id"], task_id=task_id, task=task["task"],
            read_targets=request.read_targets, write_targets=request.write_targets,
            authorized_skill_ids=skill_ids,
        )
        task_rows.append({
            "project_id": task["project_id"], "task_id": task_id,
            "task_input": task["task"], "item_id": item_id,
            "requirement_id": requirement_id, "current_run_id": requirement.get("current_run_id"),
            "source_ref": requirement["source_ref"],
        })
        bound_requests.append(bound_request)
    store._validate_scope()
    if type(item_id) is str and item_id.strip():
        session.meta.work_record_item_id = item_id.strip()
        if type(original_requirement_id) is str and original_requirement_id.strip():
            session.meta.work_record_requirement_id = original_requirement_id.strip()
    return store, item_id, original_requirement_id, task_rows, bound_requests, batch_digest


def _serialize_project_worker_read_attempts(model_turn: Any) -> tuple[bool, list[dict[str, Any]]]:
    """Compatibility wrapper for the shared strict, content-free serializer."""
    from project_workers.project_worker_read_evidence import serialize_project_worker_read_attempts
    return serialize_project_worker_read_attempts(model_turn)


def _serialize_project_worker_scope_error(model_turn: Any) -> tuple[bool, dict[str, Any] | None]:
    from project_workers.project_worker_scope_diagnostics import serialize_scope_error_detail
    return serialize_scope_error_detail(model_turn)


def _record_current_dialogue_worker_lifecycle(
    store: Any, *, session_id: str, item_id: str, requirement_id: str,
    outcome: Any, reservation: Any, expected_requirement_text: str,
) -> str:
    """Persist an exact host result without manufacturing a worker start."""
    from project_worker_host import project_worker_outcome_matches_reservation
    from project_workers.project_worker_model_loop import ProjectWorkerWriteReceipt
    from work_records import WorkRecordStaleRun
    if not project_worker_outcome_matches_reservation(reservation, outcome):
        raise ValueError("worker lifecycle does not match its host reservation")
    if (type(expected_requirement_text) is not str or not expected_requirement_text.strip()
            or getattr(getattr(store, "_session", None), "conversation_id", None) != session_id
            or getattr(reservation, "conversation_id", None) != session_id
            or getattr(reservation, "project_id", None) != getattr(outcome, "project_id", None)
            or getattr(reservation, "task_id", None) != getattr(outcome, "task_id", None)):
        raise ValueError("worker requirement/session binding is invalid")
    expected_task_id = "task-" + hashlib.sha256(
        "\0".join((session_id, item_id, requirement_id, reservation.project_id)).encode("utf-8")
    ).hexdigest()
    if reservation.task_id != expected_task_id:
        raise ValueError("worker reservation is not bound to this requirement")
    item = store.get_item(item_id)
    scope = item.get("scope") if type(item) is dict else None
    if (type(item) is not dict or type(scope) is not dict or scope.get("kind") != "independent"
            or scope.get("object_ref") not in (None, "")):
        raise ValueError("current-dialogue worker item scope changed")
    requirement = next((row for row in item.get("requirements", [])
                        if type(row) is dict and row.get("requirement_id") == requirement_id), None)
    if (requirement is None or requirement.get("text") != expected_requirement_text
            or requirement.get("source_ref") != {"kind": "project", "id": reservation.project_id}):
        raise ValueError("current-dialogue worker requirement binding changed")
    current_run_id = requirement.get("current_run_id")
    if current_run_id is None:
        if outcome.status == "blocked" and outcome.model_turn is None:
            # Host preflight rejection is a durable blocked fact, not a worker
            # start/result. record_result atomically refuses if a start races it.
            result_id = "worker-result-" + hashlib.sha256(
                "\0".join((session_id, item_id, requirement_id, reservation.worker_run_id)).encode("utf-8")
            ).hexdigest()
            error_code = (outcome.error_code if type(outcome.error_code) is str
                          and len(outcome.error_code.encode("utf-8")) <= 128 else "blocked")
            summary = json.dumps({
                "kind": "project_worker_host_lifecycle", "result_status": "blocked",
                "session_id": session_id, "item_id": item_id, "requirement_id": requirement_id,
                "project_id": reservation.project_id, "task_id": reservation.task_id,
                "worker_id": reservation.worker_id, "worker_run_id": reservation.worker_run_id,
                "reservation_id": reservation.reservation_id, "parent_run_id": reservation.parent_run_id,
                "parent_epoch": reservation.turn_epoch, "host_status": "blocked",
                "host_error_code": error_code, "worker_execution_started": False,
                "worker_result_claimed": False, "acceptance_status": "not_run",
            }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            try:
                store.record_result(
                    item_id, requirement_id, run_id=reservation.worker_run_id, result_id=result_id,
                    status="blocked", summary=summary,
                    verification={"status": "not_verified", "evidence_refs": []}, sources=[],
                )
            except WorkRecordStaleRun:
                # Another execution won the current-run CAS. Do not overwrite it.
                return "blocked_not_recorded"
            return "blocked_recorded"
        if outcome.status == "cancelled" and outcome.model_turn is None:
            return "not_started"
        raise ValueError("worker start record is missing for a non-blocked outcome")
    if current_run_id != reservation.worker_run_id:
        if outcome.status == "blocked" and outcome.model_turn is None:
            return "blocked_not_recorded"
        raise WorkRecordStaleRun("worker outcome belongs to a stale current run")

    write_receipts: list[dict[str, Any]] = []
    write_receipts_available = False
    try:
        read_attempts_available, read_attempts = _serialize_project_worker_read_attempts(outcome.model_turn)
    except Exception:
        # Do not let malformed or absent evidence block persistence of the real lifecycle.
        read_attempts_available, read_attempts = False, []
    model_turn = outcome.model_turn
    if model_turn is not None and type(model_turn.writes) is tuple and len(model_turn.writes) <= 32:
        candidate_receipts = []
        for receipt in model_turn.writes:
            if (type(receipt) is not ProjectWorkerWriteReceipt
                    or type(receipt.path) is not str or not receipt.path.strip()
                    or len(receipt.path.encode("utf-8")) > 512
                    or Path(receipt.path).is_absolute() or ".." in Path(receipt.path).parts
                    or any(type(value) is not str for value in (receipt.status, receipt.verification, receipt.error_code))
                    or type(receipt.characters_read_back) is not int or receipt.characters_read_back < 0
                    or type(receipt.readback_succeeded) is not bool):
                candidate_receipts = []
                break
            candidate_receipts.append({
                "path": receipt.path, "status": receipt.status,
                "verification": receipt.verification,
                "characters_read_back": receipt.characters_read_back,
                "error_code": receipt.error_code,
                "readback_succeeded": receipt.readback_succeeded,
            })
        else:
            write_receipts = candidate_receipts
            write_receipts_available = True
    result_id = "worker-result-" + hashlib.sha256(
        "\0".join((session_id, item_id, requirement_id, reservation.worker_run_id)).encode("utf-8")
    ).hexdigest()
    summary = json.dumps({
        "kind": "project_worker_host_lifecycle",
        "result_status": "unknown",
        "project_id": reservation.project_id,
        "task_id": reservation.task_id,
        "worker_id": reservation.worker_id,
        "worker_run_id": reservation.worker_run_id,
        "reservation_id": reservation.reservation_id,
        "parent_run_id": reservation.parent_run_id,
        "parent_epoch": reservation.turn_epoch,
        "host_status": outcome.status,
        "acceptance_status": "not_run",
        "write_receipts_available": write_receipts_available,
        "write_receipts": write_receipts,
        "read_attempts_available": read_attempts_available,
        "read_attempts": read_attempts,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    store.record_project_scoped_result_if_current_run(
        item_id, requirement_id,
        run_id=reservation.worker_run_id,
        result_id=result_id,
        status="unknown",
        summary=summary,
        project_id=reservation.project_id,
        verification={
            "status": "not_verified", "evidence_refs": [],
            "host_execution": {
                "sequence": reservation.turn_epoch,
                "finish_reason": _worker_lifecycle_finish_reason(outcome.status),
            },
        },
        sources=[],
    )
    return "unknown_recorded"

def _record_current_dialogue_worker_unknown(
    store: Any, *, session_id: str, item_id: str, requirement_id: str,
    reservation: Any, reason: str,
) -> bool:
    """Settle only a verified begun reservation as unknown, without result/card claims."""
    if (reason not in {"worker_outcome_missing", "worker_outcome_identity_mismatch"}
            or getattr(getattr(store, "_session", None), "conversation_id", None) != session_id
            or getattr(reservation, "conversation_id", None) != session_id
            or type(item_id) is not str or type(requirement_id) is not str):
        return False
    item = store.get_item(item_id)
    if type(item) is not dict:
        return False
    requirement = next((row for row in item.get("requirements", [])
                        if type(row) is dict and row.get("requirement_id") == requirement_id), None)
    worker_run_id = getattr(reservation, "worker_run_id", None)
    if (requirement is None or type(worker_run_id) is not str
            or requirement.get("current_run_id") != worker_run_id):
        return False
    result_id = "worker-result-" + hashlib.sha256(
        "\0".join((session_id, item_id, requirement_id, worker_run_id)).encode("utf-8")
    ).hexdigest()
    summary = json.dumps({
        "kind": "project_worker_host_lifecycle",
        "result_status": "unknown",
        "project_id": reservation.project_id,
        "task_id": reservation.task_id,
        "worker_id": reservation.worker_id,
        "worker_run_id": worker_run_id,
        "reservation_id": reservation.reservation_id,
        "parent_run_id": reservation.parent_run_id,
        "parent_epoch": reservation.turn_epoch,
        "host_status": "unknown",
        "outcome_integrity": reason,
        "acceptance_status": "not_run",
        "worker_result_claimed": False,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    try:
        store.record_result_if_current_run(
            item_id, requirement_id, run_id=worker_run_id, result_id=result_id,
            status="unknown", summary=summary,
            verification={"status": "not_verified", "evidence_refs": []}, sources=[],
        )
    except Exception:
        return False
    return True

def reconcile_project_worker_batch_outcomes(binding_rows, reservations, outcomes):
    """Keep only exact per-task outcomes; describe unresolved reservations as unknown."""
    from project_worker_host import (
        ProjectWorkerHostOutcome, ProjectWorkerReservation,
        project_worker_outcome_matches_reservation,
    )

    rows = list(binding_rows) if isinstance(binding_rows, (list, tuple)) else []
    reserved = list(reservations) if isinstance(reservations, (list, tuple)) else []
    raw_outcomes = list(outcomes) if isinstance(outcomes, (list, tuple)) else []
    expected = {}
    invalid_expected = set()
    for index, reservation in enumerate(reserved):
        row = rows[index] if index < len(rows) else None
        row_task_id = row.get("task_id") if type(row) is dict else None
        if type(reservation) is not ProjectWorkerReservation or type(reservation.task_id) is not str:
            if type(row_task_id) is str:
                expected.setdefault(row_task_id, (row, None))
                invalid_expected.add(row_task_id)
            continue
        task_id = reservation.task_id
        if task_id in expected:
            invalid_expected.add(task_id)
            continue
        expected[task_id] = (row if type(row) is dict else {}, reservation)
        if (type(row) is not dict or row_task_id != task_id
                or row.get("project_id") != reservation.project_id
                or row.get("worker_id") != reservation.worker_id
                or row.get("run_id") != reservation.worker_run_id):
            invalid_expected.add(task_id)
            if type(row_task_id) is str:
                expected.setdefault(row_task_id, (row, None))
                invalid_expected.add(row_task_id)
    for index in range(len(reserved), len(rows)):
        row = rows[index]
        task_id = row.get("task_id") if type(row) is dict else None
        if type(task_id) is str:
            expected.setdefault(task_id, (row, None))
            invalid_expected.add(task_id)

    received_by_task = {}
    unexpected_count = 0
    for outcome in raw_outcomes:
        if (type(outcome) is not ProjectWorkerHostOutcome or type(outcome.task_id) is not str
                or outcome.task_id not in expected):
            unexpected_count += 1
            continue
        received_by_task.setdefault(outcome.task_id, []).append(outcome)

    verified = []
    unknown = []
    for task_id, (row, reservation) in expected.items():
        candidates = received_by_task.get(task_id, [])
        valid = (task_id not in invalid_expected and reservation is not None and type(row) is dict
                 and len(candidates) == 1
                 and project_worker_outcome_matches_reservation(reservation, candidates[0])
                 and candidates[0].project_id == row.get("project_id")
                 and candidates[0].task_id == row.get("task_id"))
        if valid:
            verified.append((row, reservation, candidates[0]))
            continue
        unknown.append({
            "task_id": task_id,
            "project_id": row.get("project_id") if type(row) is dict else None,
            "item_id": row.get("item_id") if type(row) is dict else None,
            "requirement_id": row.get("requirement_id") if type(row) is dict else None,
            "worker_id": getattr(reservation, "worker_id", None),
            "worker_run_id": getattr(reservation, "worker_run_id", None),
            "reservation_id": getattr(reservation, "reservation_id", None),
            "status": "unknown",
            "dispatch_status": "unknown",
            "error_code": "worker_outcome_missing" if not candidates else "worker_outcome_identity_mismatch",
            "record_lifecycle_status": "unknown_not_recorded",
        })
    return tuple(verified), tuple(unknown), unexpected_count
