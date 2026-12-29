"""Decode model-proposed batches without granting permissions or reserving workers."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from project_workers.project_worker_limits import _MAX_WORKER_BATCH_SIZE, schedule_dispatch_batch_max

if TYPE_CHECKING:
    from project_worker_host import ProjectWorkerHostRequest


class InvalidWorkerRequest(ValueError):
    pass


@dataclass(frozen=True)
class WorkerBatch:
    requests: list[ProjectWorkerHostRequest]
    schedule_candidates: list[dict[str, Any]]
    independent_write: dict[str, str] | None
    requested_tests: list[str]


def parse_worker_batch(arguments: dict[str, Any]) -> WorkerBatch:
    from project_worker_host import ProjectWorkerHostRequest

    if type(arguments) is not dict or not arguments or not set(arguments) <= {
            "workers", "independent_write", "schedule_candidate", "schedule_candidates"}:
        raise InvalidWorkerRequest("worker dispatch accepts only explicit workers, schedule candidates, and one independent_write request")
    worker_items = arguments.get("workers")
    if "workers" in arguments and (
        type(worker_items) is not list or not 1 <= len(worker_items) <= _MAX_WORKER_BATCH_SIZE
    ):
        raise InvalidWorkerRequest(
            f"project worker batch must be a one-to-{_MAX_WORKER_BATCH_SIZE}-item list"
        )
    schedule_claim_requested = ("schedule_candidate" in arguments or "schedule_candidates" in arguments)
    if "schedule_candidate" in arguments and "schedule_candidates" in arguments:
        raise InvalidWorkerRequest("provide either one schedule_candidate or a schedule_candidates batch, not both")
    schedule_candidates = ([arguments["schedule_candidate"]]
                           if "schedule_candidate" in arguments
                           else arguments.get("schedule_candidates", []))
    if schedule_claim_requested and (
            type(schedule_candidates) is not list or not 1 <= len(schedule_candidates) <= schedule_dispatch_batch_max()
            or any(type(candidate) is not dict
                   or set(candidate) != {"project_id", "item_id", "requirement_id", "priority"}
                   or any(type(candidate.get(key)) is not str or not candidate[key].strip()
                          for key in ("project_id", "item_id", "requirement_id"))
                   or type(candidate.get("priority")) is not int or not 0 <= candidate["priority"] <= 5
                   for candidate in schedule_candidates)
            or len({(c["project_id"], c["item_id"], c["requirement_id"])
                    for c in schedule_candidates}) != len(schedule_candidates)):
        raise InvalidWorkerRequest(
            f"schedule candidates must name one to {schedule_dispatch_batch_max()} distinct exact project/item/requirement identities"
        )
    if schedule_claim_requested and (worker_items is None or len(worker_items) != len(schedule_candidates)):
        raise InvalidWorkerRequest("each schedule candidate requires one explicitly supplied worker task with explicit read/write targets")
    independent_spec = arguments.get("independent_write")
    if "independent_write" in arguments and independent_spec is None:
        raise InvalidWorkerRequest("independent_write must be a single explicit object")
    if "workers" not in arguments and "independent_write" not in arguments:
        raise InvalidWorkerRequest("dispatch requires project workers or one independent_write")
    if independent_spec is not None and (
        type(independent_spec) is not dict
        or set(independent_spec) != {"target_path", "content"}
        or type(independent_spec.get("target_path")) is not str
        or not independent_spec["target_path"].strip()
        or type(independent_spec.get("content")) is not str
        or len(independent_spec["content"]) > 1_000_000
    ):
        raise InvalidWorkerRequest("independent_write must name exactly one bounded target_path and content")
    requests = []
    item_keys = {"project_id", "task", "read_targets", "write_targets"}
    for item in worker_items or []:
        if (type(item) is not dict or set(item) not in (item_keys, item_keys | {"pytest_target"})
                or ("pytest_target" in item and (type(item["pytest_target"]) is not str or not item["pytest_target"].strip()))
                or type(item.get("project_id")) is not str
                or type(item.get("task")) is not str
                or type(item.get("read_targets")) is not list
                or type(item.get("write_targets")) is not list
                or any(type(path) is not str for path in item.get("read_targets", []))
                or any(type(path) is not str for path in item.get("write_targets", []))):
            raise InvalidWorkerRequest("each worker requires explicit project_id, task and path lists")
        requests.append(ProjectWorkerHostRequest(
            project_id=item["project_id"], task_id=uuid4().hex,
            task=item["task"], read_targets=tuple(item["read_targets"]),
            write_targets=tuple(item["write_targets"]),
        ))
    tests = [item["pytest_target"] for item in worker_items or [] if "pytest_target" in item]
    return WorkerBatch(requests, schedule_candidates, independent_spec, tests)
