"""Wire types for the single desktop chat and its workspace workers (no session state)."""
from typing import Literal, TypedDict


class PersonalArc(TypedDict):
    id: str
    stage: int


class _WorldEventOptions(TypedDict, total=False):
    sourceId: str


class WorldEvent(_WorldEventOptions):
    lane: str
    origin: str
    title: str
    body: str


class CompanionWorldContextPayload(TypedDict):
    version: Literal[1]
    sceneId: str
    activityId: str
    personalArc: PersonalArc
    events: list[WorldEvent]


class _UserOptions(TypedDict, total=False):
    session_id: str
    attachments: list[str]
    force_agent: bool
    active_doc: str
    active_doc_selection: str
    turn_mode: Literal['agent', 'ask']
    companion_world_context: CompanionWorldContextPayload


class UserMessage(_UserOptions):
    type: Literal['user.message']
    request_id: str
    text: str


class _Receipt(TypedDict):
    session_id: str
    request_id: str


class MessagePersisted(_Receipt):
    type: Literal['user.message.persisted']


class _Chat(_Receipt):
    work_run_id: str


class ChatStart(_Chat):
    type: Literal['chat.start']


class ChatDelta(_Chat):
    type: Literal['chat.delta']
    text: str


class ChatDone(_Chat):
    type: Literal['chat.done']
    text: str
    finish_reason: str


class _Diagnostic(TypedDict, total=False):
    diagnostic_id: str


class ChatError(_Chat, _Diagnostic):
    type: Literal['chat.error']
    code: str
    message: str


class ChatCancelled(TypedDict):
    type: Literal['chat.cancel.result']
    request_id: str
    accepted: bool


class _Delivery(TypedDict, total=False):
    reason: str
    delivery_stage: Literal['next_model_request_context']


class WorkInstructionState(_Receipt, _Delivery):
    type: Literal['work.instruction.state']
    run_id: str
    state: Literal['queued', 'delivered', 'undelivered']


class _OrchestrationOptions(TypedDict, total=False):
    reason: str


class OrchestrationState(_Receipt, _OrchestrationOptions):
    type: Literal['companion.orchestration.state']
    run_id: str
    state: Literal['dispatching', 'active', 'undelivered']


class _Feedback(TypedDict, total=False):
    project_name: str
    reason: str | None


class WorkerFeedback(_Receipt, _Feedback):
    type: Literal['project.worker.feedback.state']
    project_id: str
    run_id: str
    state: Literal['queued', 'in_worker_request', 'undelivered']


class ProjectWorkerActivityEvent(TypedDict):
    type: Literal['activity.update']
    run_id: str
    session_id: str
    activity_source: Literal['project_workers']
    batch_seq: int
    phase: Literal['started', 'returned']
    project_id: str
    started: int
    returned: int
    total: int
    text: str


SERVER_EVENTS = (MessagePersisted, ChatStart, ChatDelta, ChatDone, ChatError, ChatCancelled,
                 WorkInstructionState, OrchestrationState, WorkerFeedback, ProjectWorkerActivityEvent)
