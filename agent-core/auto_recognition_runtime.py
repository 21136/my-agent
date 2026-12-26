from __future__ import annotations

import asyncio
import json
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class RuntimeDependencies:
    target_resolver: Callable[[Any], tuple[Any, str]]
    model_request_scope: Callable[..., Any]
    atomic_store_guard: Callable[..., Any]
    client_adapter_factory: Callable[[Any, Any, Any], Any]


def _emit_auto_recognition_result(
    bridge: WsBridge, candidate: Any, status: str, *, diagnostic_error: BaseException | None = None,
    failure_stage: str | None = None,
) -> None:
    with bridge._result_view_write_lock:
        if (bridge._connection_closed.is_set() or bridge._session_binding_transitions
                or not callable(bridge._session_provider) or bridge._session_provider() is not candidate.session):
            return
        try:
            known_statuses = {
                'recorded', 'already_recorded', 'append_not_allowed', 'queue_full',
                'capacity_exhausted', 'no_terminal', 'unknown', 'attachment_excluded',
                'cancelled', 'storage_not_authorized', 'not_authorized', 'stale_context',
                'uncertain', 'storage_uncertain', 'not_recorded', 'skipped_explicit',
                'no_candidate', 'skipped', 'invalid_request', 'request_conflict',
                'unavailable', 'invalid_candidate', 'awaiting_host_run',
            }
            safe_status = status if type(status) is str and status in known_statuses else 'unknown'
            known_stages = {
                'recognition_or_session_validation', 'recognition_output_validation',
                'storage_identity_verification', 'storage_commit_unconfirmed',
                'terminal_commit_identity_verification', 'terminal_atomic_commit_unconfirmed',
                'recognition_provider_exception', 'recognition_preparation_exception', 'recognition_queue_pump',
                'post_turn_commit_exception', 'terminal_evidence_missing',
                'result_status_unknown', 'unclassified_exception',
            }
            safe_stage = failure_stage if type(failure_stage) is str and failure_stage in known_stages else None
            if safe_stage is None:
                safe_stage = {
                    'no_terminal': 'terminal_evidence_missing',
                    'unknown': 'result_status_unknown',
                    'storage_uncertain': 'storage_commit_unconfirmed',
                    'uncertain': 'unclassified_exception' if diagnostic_error is not None else 'result_status_unknown',
                }.get(safe_status)
            bridge.emit({'type': 'work-record.auto-recognition.result',
                         'session_id': candidate.session.conversation_id,
                         'request_id': candidate.request_id, 'status': safe_status})
            # Existing desktop understands this session-scoped result protocol.
            # Ordinary no-candidate chat is deliberately quiet in the UI.
            if safe_status in {'not_recorded', 'skipped_explicit', 'no_candidate', 'skipped'}:
                return
            messages = {
                'recorded': '工作记录已保存并关联原回合；事项仍为未知、未经验证。',
                'already_recorded': '本条消息此前已记录，本次未重复写入。',
                'append_not_allowed': '候选需要追加已有事项；当前仅允许新建，未写入。',
                'queue_full': '识别队列已满，本条消息未识别；普通工作不会重做。',
                'capacity_exhausted': '本连接的识别请求保护已达上限，本条消息未识别；普通对话仍会继续。',
                'no_terminal': '缺少可核验的回合终态或请求编号；工作记录结果未知，请核对；聊天消息是否保存请以消息保存回执为准。',
                'unknown': '工作记录结果未知，无法确认是否识别或写入；请核对记录，不要重做原工作。',
                'attachment_excluded': '当前策略不对带附件的消息进行自动工作记录识别；附件仍按原聊天流程处理，不代表回合缺少终态。',
                'cancelled': '本条识别已取消或会话已变；已启动的外发无法撤回，不会重做原工作。',
                'storage_not_authorized': '本条候选未获保存授权，未写入。',
                'not_authorized': '本次授权未通过；工作记录未写入。',
                'stale_context': '本条候选的会话或记录快照已变化，未写入。',
                'uncertain': '识别或保存结果无法确认，请核对记录，不要重做原工作。',
                'storage_uncertain': '保存结果无法确认，请核对记录，不要重做原工作。',
            }
            outcome = (safe_status if safe_status in {'recorded', 'already_recorded', 'append_not_allowed'} else
                       'uncertain' if safe_status in {'uncertain', 'storage_uncertain', 'no_terminal', 'unknown'} else 'not_recorded')
            text = messages.get(safe_status, '本条识别未完成或未保存；不会重做原工作。')
            diagnostic_id = None
            if outcome == 'uncertain':
                diagnostic_id = bridge.capture_error_diagnostic(
                    {'type': 'work-record.post-turn.result', 'outcome': outcome,
                     'session_id': candidate.session.conversation_id,
                     'request_id': candidate.request_id, 'message': text,
                     'status': safe_status, 'failure_stage': safe_stage},
                    exception=diagnostic_error, origin='work_record_recognition_or_commit',
                    title='工作记录处理遇到问题',
                )
            if candidate.request_id:
                event = {'type': 'work-record.post-turn.result',
                         'session_id': candidate.session.conversation_id,
                         'request_id': candidate.request_id, 'outcome': outcome,
                         'message': text, 'status': safe_status}
                if safe_stage:
                    event['failure_stage'] = safe_stage
                if diagnostic_id:
                    event['diagnostic_id'] = diagnostic_id
                bridge.emit(event)
            elif (callable(bridge._session_provider) and bridge._session_provider() is candidate.session):
                bridge.emit({'type': 'notice', 'text': text})
            if diagnostic_id and not candidate.request_id:
                bridge.schedule_captured_diagnostic(diagnostic_id)
                bridge.publish_diagnostic(diagnostic_id, candidate.session)
        except Exception:
            pass


def _auto_recognition_binding(bridge: WsBridge, candidate: Any) -> bool:
    """Caller holds the same short lock as session change and revoke."""
    try:
        return (not bridge._connection_closed.is_set() and not bridge._session_binding_transitions
                and bridge._auto_recognition_session is candidate.session
                and callable(bridge._session_provider) and bridge._session_provider() is candidate.session
                and bridge._auto_recognition_preference_enabled_locked()
                and candidate.cancel_generation == bridge._post_turn_generation)
    except Exception:
        bridge._auto_recognition_preference_failed = True
        bridge._auto_recognition_opt_out = True
        try:
            bridge._revoke_auto_recognition_locked()
        except Exception:
            bridge._auto_recognition_session = None
        return False


def _auto_recognition_target(paths: AgentPaths) -> tuple[Any, str]:
    """Resolve only the designated HTTPS provider, not an arbitrary model alias."""
    from llm_models import ModelEntry, ModelRegistry
    from llm_client import _confirmed_endpoint
    entry = ModelRegistry.load(paths).resolve('0x567-flash')
    if (type(entry) is not ModelEntry or entry.id != '0x567-flash'
            or entry.vendor != '0x567' or entry.provider_model != 'gpt-6-luna'):
        raise ValueError('recognition model is not the authorized provider')
    endpoint, url = _confirmed_endpoint(entry)
    if (url.port not in (None, 443) or
            not (url.host == '0x567.com' or url.host.endswith('.0x567.com'))):
        raise ValueError('recognition endpoint is not the authorized provider')
    return entry, endpoint


class _AutoRecognitionClient:
    """One outbound request; current user text and sanitized same-session view only."""
    def __init__(self, client: Any, bridge: WsBridge, candidate: Any,
                 target_resolver: Callable[[Any], tuple[Any, str]] | None = None):
        self._client, self._bridge, self._candidate = client, bridge, candidate
        self._target_resolver = target_resolver or _auto_recognition_target
        self.paths = getattr(client, 'paths', None)
        self._started = False
        self.failed = False
        self.last_error: BaseException | None = None

    def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        from work_records_luna_intent import MODEL_ID, _SYSTEM
        if (kwargs != {'model': MODEL_ID, 'tools': [], 'temperature': 0.0,
                       'response_format': {'type': 'json_object'}}
                or type(messages) is not list or len(messages) != 2
                or messages[0] != {'role': 'system', 'content': _SYSTEM}
                or type(messages[1]) is not dict or set(messages[1]) != {'role', 'content'}
                or messages[1]['role'] != 'user'):
            raise ValueError('unexpected recognition provider payload')
        payload = json.loads(messages[1]['content'])
        if (type(payload) is not dict or set(payload) != {'text', 'recognition_view', 'current_project_available'}
                or payload['text'] != self._candidate.text or type(payload['current_project_available']) is not bool
                or type(payload['recognition_view']) is not list):
            raise ValueError('unexpected recognition content')
        for item in payload['recognition_view']:
            if (type(item) is not dict or set(item) != {'item_id', 'title', 'scope'}
                    or type(item['item_id']) is not str or type(item['title']) is not str
                    or item['scope'] not in ({'kind': 'independent'}, {'kind': 'project'})):
                raise ValueError('unexpected recognition view')
        # The service's project-availability flag is deliberately omitted: the
        # user's authorization covers only current text and the item view.
        safe_messages = [messages[0], {'role': 'user', 'content': json.dumps(
            {'text': payload['text'], 'recognition_view': payload['recognition_view']},
            ensure_ascii=False, separators=(',', ':'))}]
        entry, endpoint = self._target_resolver(self._bridge.paths)
        frozen_payload = {'model': entry.provider_model, 'messages': safe_messages, 'temperature': 0.0,
                          'stream': False, 'response_format': {'type': 'json_object'}}
        preview = json.dumps({'model_id': entry.id, 'vendor': entry.vendor, 'endpoint': endpoint,
                              'session_id': self._candidate.session.conversation_id,
                              'provider_payload': frozen_payload}, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), allow_nan=False)
        def permit(shown: str, allow_approve_all: bool) -> str:
            with self._bridge._result_view_write_lock:
                if (shown != preview or allow_approve_all is not False or self._started
                        or not _auto_recognition_binding(self._bridge, self._candidate)):
                    return 'n'
                self._started = True  # authorization linearizes; network I/O holds no lock
                return 'y'
        def before_send() -> bool:
            # Re-read durable preference after request/client setup, at the last safe gate.
            with self._bridge._result_view_write_lock:
                return _auto_recognition_binding(self._bridge, self._candidate)
        try:
            response = self._client.chat_confirmed_json(safe_messages, model_id=MODEL_ID,
                session_id=self._candidate.session.conversation_id,
                expected_preview_json=preview, confirm_fn=permit, before_send_fn=before_send)
            content = response if isinstance(response, str) else getattr(response, 'content', None)
            if (not isinstance(content, str) or (not isinstance(response, str) and getattr(response, 'tool_calls', None))):
                self.failed = True
                self.last_error = ValueError('recognition provider returned no usable JSON content')
            else:
                from work_records_luna_intent import _unique_object
                parsed = json.loads(content, object_pairs_hook=_unique_object)
                if type(parsed) is not dict or set(parsed) not in (
                    {'action', 'kind', 'title', 'requirement', 'scope'},
                    {'action', 'kind', 'title', 'requirement', 'scope', 'item_id'},
                ):
                    self.failed = True
                    self.last_error = ValueError('recognition provider JSON did not match the expected candidate shape')
            return response
        except Exception as exc:
            self.failed = True
            self.last_error = exc
            raise


def _auto_recognition_prepare(candidate: Any, bridge: WsBridge, state: dict[str, Any], deps: RuntimeDependencies) -> tuple[Any, Any, bool, BaseException | None]:
    from llm_client import LLMClient
    from work_records_service import WorkRecordCaptureService
    from work_record_recognition_queue import QueueStatus
    raw_client = LLMClient(paths=bridge.paths)
    # Each claim owns this event; a later ordinary turn never clears it.
    raw_client.set_cancel_event(state['cancel_event'])
    client = deps.client_adapter_factory(raw_client, bridge, candidate)
    def valid() -> bool:
        with bridge._result_view_write_lock:
            if not _auto_recognition_binding(bridge, candidate):
                return False
            ticket = state.get('ticket')
            return ticket is None or bridge._auto_recognition_queue.ticket_status(ticket, bridge, candidate.session) is QueueStatus.CANDIDATE_READY
    def confirm(preview: str) -> tuple[str, str]:
        if preview.startswith('工作记录单次外发确认\n'):
            return ('y', str(uuid.uuid4())) if valid() else ('n', '')
        if preview.startswith('工作记录本地落盘确认\n'):
            fields = state.get('candidate_fields')
            if type(fields) is not dict or type(state.get('expected_write_json')) is not str:
                return 'n', ''
            exact = json.dumps(fields, ensure_ascii=False, sort_keys=True, indent=2)
            return bridge.confirm_auto_record_candidate(
                preview + '\n本次实际拟存字段和关联的宿主事实：\n' + exact
                + '\n原始宿主 run_id：' + candidate.run_id
                + '\n结果仍为未知、未经验证（not_verified）；工具回执和助理摘录不保存（not_stored）。',
                session=candidate.session, binding_is_valid=valid, work_record_candidate=fields)
        return 'n', ''
    service = WorkRecordCaptureService(session=candidate.session, client=client, confirm=confirm,
                 host_binding_is_valid=valid, commit_critical_section=lambda: bridge._result_view_write_lock,
                 write_policy='create_or_append')
    with deps.model_request_scope("work_record", candidate.request_id, run_id=candidate.run_id, cancel_event=state['cancel_event']):
        result = service.recognize_candidate(candidate.text, request_id=candidate.request_id,
                                             track_run=True, defer_commit_until_terminal=True)
    if getattr(result, 'failure_stage', None):
        state['failure_stage'] = result.failure_stage
    if getattr(result, 'diagnostic_error', None) is not None:
        state['diagnostic_error'] = result.diagnostic_error
    return service, result, client.failed or (result.status == 'not_recorded' and not client._started), client.last_error


def _auto_recognition_commit(candidate: Any, bridge: WsBridge, state: dict[str, Any], service: Any, proposal: Any, deps: RuntimeDependencies) -> str:
    from work_records_service import WorkRecordTerminalRunReceipt
    ticket = state['ticket']
    try:
        from evolution.context import normalize_host_run_id
        # Use the service-owned immutable recognition snapshot, not mutable model or UI fields.
        with service._candidate_lock:
            values = service._recognition_candidates.get(proposal)
        if not isinstance(values, tuple) or len(values) != 10:
            return 'invalid_candidate'
        (session, request_id, key, snapshot_json, title, requirement, scope_json,
         target, track_run, defer_commit) = values
        scope = json.loads(scope_json)
        snapshot = json.loads(snapshot_json)
        run_id = normalize_host_run_id(candidate.run_id)
        if (session is not candidate.session or request_id != candidate.request_id
                or (target is not None and (type(target) is not str or not target))
                or track_run is not True or defer_commit is not True
                or type(title) is not str or not title or title != title.strip()
                or type(requirement) is not str or not requirement or requirement != requirement.strip()
                or type(snapshot) is not dict or not run_id):
            return 'invalid_candidate'
        if scope == {'kind': 'independent'}:
            stored_scope = {'kind': 'independent', 'object_ref': None}
        elif (type(scope) is dict and set(scope) == {'kind', 'project_id'}
              and scope['kind'] == 'project' and type(scope['project_id']) is str
              and scope['project_id'] and scope['project_id'] == scope['project_id'].strip()):
            stored_scope = dict(scope)
        else:
            return 'invalid_candidate'
        target_rows = [row for row in snapshot.get('items', [])
                       if type(row) is dict and row.get('item_id') == target] if target is not None else []
        if target is not None:
            if (len(target_rows) != 1 or target_rows[0].get('scope') != stored_scope
                    or type(target_rows[0].get('title')) is not str or not target_rows[0]['title']):
                return 'invalid_candidate'
            display_title = target_rows[0]['title']
        else:
            display_title = title
        state['candidate_fields'] = {
            'title': display_title, 'requirement': requirement, 'scope': stored_scope,
            'session_id': session.conversation_id, 'request_id': request_id, 'run_id': run_id,
            'sequence': candidate.sequence, 'terminal_state': 'settled', 'finish_reason': candidate.finish_reason,
        }
        terminal = {'run_id': run_id, 'sequence': candidate.sequence,
                    'terminal_state': 'settled', 'finish_reason': candidate.finish_reason}
        if target is None:
            expected_method = 'create_item_with_requirement'
            expected_write = {
                'title': title, 'scope': scope, 'requirement': requirement, 'event_id': request_id,
                'idempotency_key': key, 'expected_snapshot': snapshot, 'return_commit_status': True,
                'terminal_run': terminal, 'result_evidence': None,
            }
        else:
            state['candidate_fields'].update(operation='append_requirement', item_id=target)
            expected_method = 'add_requirement'
            expected_write = {
                'item_id': target, 'text': requirement, 'event_id': request_id,
                'idempotency_key': key, 'expected_snapshot': snapshot, 'return_commit_status': True,
                'terminal_run': terminal, 'expected_scope': stored_scope,
            }
        state['expected_write_json'] = json.dumps(expected_write, ensure_ascii=False, sort_keys=True,
                                                  separators=(',', ':'), allow_nan=False)
        prepared = service.confirm_candidate(proposal)
        if prepared.status != 'awaiting_host_run' or prepared.prepared_capture is None:
            if getattr(prepared, 'failure_stage', None):
                state['failure_stage'] = prepared.failure_stage
            if getattr(prepared, 'diagnostic_error', None) is not None:
                state['diagnostic_error'] = prepared.diagnostic_error
            return prepared.status
        service._store = deps.atomic_store_guard(service._store, bridge._auto_recognition_queue,
                     bridge, candidate.session, ticket, expected_write_json=state['expected_write_json'],
                     expected_session_id=state['candidate_fields']['session_id'], expected_write_method=expected_method)
        receipt = WorkRecordTerminalRunReceipt(candidate.session.conversation_id, candidate.request_id,
                    candidate.run_id, 'settled', candidate.sequence, candidate.finish_reason)
        committed = service.commit_prepared_capture(prepared.prepared_capture, receipt=receipt)
        if getattr(committed, 'failure_stage', None):
            state['failure_stage'] = committed.failure_stage
        if getattr(committed, 'diagnostic_error', None) is not None:
            state['diagnostic_error'] = committed.diagnostic_error
        return committed.status
    except Exception as exc:
        state['diagnostic_error'] = exc
        state['failure_stage'] = 'post_turn_commit_exception'
        return 'uncertain'
    finally:
        bridge._auto_recognition_queue.discard_candidate(ticket, bridge, candidate.session)


def _finish_background_handle(active: dict[str, Any] | None, status: str) -> None:
    handle = active.get('handle') if active else None
    if handle is None or active.get('handle_finished'):
        return
    active['handle_finished'] = True
    try:
        handle.finish(status if status in {'succeeded', 'failed', 'cancelled'} else 'failed')
    except Exception:
        pass


async def _auto_recognition_drain(bridge: WsBridge, deps: RuntimeDependencies) -> None:
    try:
        await _auto_recognition_drain_impl(bridge, deps)
    except asyncio.CancelledError:
        with bridge._result_view_write_lock:
            active = bridge._auto_recognition_active
            if active is not None:
                active['cancel_event'].set()
                if not active['reported']:
                    active['reported'] = True
                    _emit_auto_recognition_result(bridge, active['candidate'], 'cancelled')
            _finish_background_handle(active, 'cancelled')
            bridge._auto_recognition_active = None
            bridge._auto_recognition_worker = None
        raise
    except Exception as exc:
        # Never leave a failed pump silently blocking this connection's queue.
        with bridge._result_view_write_lock:
            active = bridge._auto_recognition_active
            _finish_background_handle(active, 'cancelled' if active and active['cancel_event'].is_set() else 'failed')
            if active is not None and not active['reported']:
                active['reported'] = True
                _emit_auto_recognition_result(bridge, active['candidate'], 'uncertain', diagnostic_error=exc,
                                              failure_stage='recognition_queue_pump')
            for candidate in bridge._auto_recognition_pending.values():
                _emit_auto_recognition_result(bridge, candidate, 'uncertain', diagnostic_error=exc,
                                              failure_stage='recognition_queue_pump')
            bridge._auto_recognition_pending.clear()
            try:
                bridge._revoke_auto_recognition_locked()
            finally:
                bridge._auto_recognition_active = None
                bridge._auto_recognition_worker = None


async def _auto_recognition_drain_impl(bridge: WsBridge, deps: RuntimeDependencies) -> None:
    from work_record_recognition_queue import QueueStatus
    while True:
        with bridge._result_view_write_lock:
            queue_ = bridge._auto_recognition_queue
            lease = queue_.claim_next() if queue_ is not None else None
            if lease is None:
                bridge._auto_recognition_worker = None
                return
            candidate = bridge._auto_recognition_pending.pop(lease.request_token, None)
            if candidate is None:
                queue_.finish_recognition(lease, bridge, bridge._auto_recognition_session, candidate=False)
                continue
            handle = None
            try:
                handle = bridge.background_tasks.try_start('auto_recognition', candidate.session.conversation_id,
                                                           candidate.request_id, limit=1)
            except Exception:
                handle = None
            if handle is None:
                queue_.finish_recognition(lease, bridge, candidate.session, candidate=False)
                _emit_auto_recognition_result(bridge, candidate, 'cancelled')
                continue
            cancel_event = getattr(handle, 'cancel_event', None) if handle is not None else None
            if not isinstance(cancel_event, threading.Event):
                cancel_event = threading.Event()
            active = {'candidate': candidate, 'reported': False, 'cancel_event': cancel_event, 'handle': handle}
            bridge._auto_recognition_active = active
        state: dict[str, Any] = {'ticket': None, 'cancel_event': active['cancel_event']}
        try:
            service, result, provider_failed, diagnostic_error = await asyncio.to_thread(
                _auto_recognition_prepare, candidate, bridge, state, deps,
            )
            if diagnostic_error is not None:
                state['diagnostic_error'] = diagnostic_error
            has_candidate = result.status == 'candidate' and result.candidate is not None and not provider_failed
        except asyncio.CancelledError:
            _finish_background_handle(active, 'cancelled')
            raise
        except Exception as exc:
            service, result, has_candidate, provider_failed = None, None, False, True
            state['diagnostic_error'] = exc
        with bridge._result_view_write_lock:
            still_bound = _auto_recognition_binding(bridge, candidate)
            completion = queue_.finish_recognition(lease, bridge, candidate.session,
                                                  candidate=has_candidate and still_bound)
            if bridge._auto_recognition_active is active:
                bridge._auto_recognition_active = None
            if completion.status is QueueStatus.CANDIDATE_READY:
                state['ticket'] = completion.ticket
        # Recognition capacity ends here. Local/user confirmation and commit are a
        # separate post-turn task and must not block the next recognition claim.
        recognition_status = getattr(result, 'status', 'uncertain')
        handle_outcome = ('cancelled' if active['cancel_event'].is_set() or not still_bound
                          or completion.status is QueueStatus.REVOKED else
                          'failed' if provider_failed or recognition_status in {'uncertain', 'storage_uncertain', 'unknown'}
                          else 'succeeded')
        _finish_background_handle(active, handle_outcome)
        if completion.status is QueueStatus.CANDIDATE_READY:
            async def confirm_and_commit(candidate=candidate, service=service, result=result, state=state, active=active):
                try:
                    status = await asyncio.to_thread(_auto_recognition_commit, candidate, bridge, state, service, result.candidate, deps)
                except Exception as exc:
                    status = 'uncertain'
                    state['diagnostic_error'] = exc
                _emit_auto_recognition_result(bridge, candidate, status,
                                              diagnostic_error=state.get('diagnostic_error'),
                                              failure_stage=state.get('failure_stage'))
            task = asyncio.create_task(confirm_and_commit())
            bridge._post_turn_tasks.add(task)
            task.add_done_callback(bridge._post_turn_tasks.discard)
        elif not active['reported']:
            status = ('cancelled' if not still_bound or completion.status is QueueStatus.REVOKED else
                      'uncertain' if provider_failed else getattr(result, 'status', 'uncertain'))
            _emit_auto_recognition_result(bridge, candidate, status,
                                          diagnostic_error=state.get('diagnostic_error'),
                                          failure_stage=state.get('failure_stage') or
                                          ('recognition_preparation_exception' if provider_failed else None))



def _enqueue_auto_recognition(bridge: WsBridge, candidate: Any, deps: RuntimeDependencies) -> None:
    from work_record_recognition_queue import QueueStatus
    with bridge._result_view_write_lock:
        if not _auto_recognition_binding(bridge, candidate):
            _emit_auto_recognition_result(bridge, candidate, 'cancelled')
            return
        admission = bridge._auto_recognition_queue.enqueue(bridge, candidate.session)
        if admission.status is not QueueStatus.ENQUEUED:
            _emit_auto_recognition_result(bridge, candidate, 'queue_full' if admission.status is QueueStatus.FULL else 'cancelled')
            return
        bridge._auto_recognition_pending[admission.request_token] = candidate
        if bridge._auto_recognition_worker is None:
            bridge._auto_recognition_worker = asyncio.create_task(_auto_recognition_drain(bridge, deps))
            bridge._post_turn_tasks.add(bridge._auto_recognition_worker)
            bridge._auto_recognition_worker.add_done_callback(bridge._post_turn_tasks.discard)


def _cancel_auto_recognition_work_locked(bridge: Any) -> None:
    """Report and release waiting content; an already-started send cannot be recalled."""
    active = bridge._auto_recognition_active
    if active is not None:
        active['cancel_event'].set()
        handle = active.get('handle')
        if handle is not None:
            try:
                handle.cancel()
            except Exception:
                pass
    if active is not None and not active['reported']:
        active['reported'] = True
        _emit_auto_recognition_result(bridge, active['candidate'], 'cancelled')
    for candidate in bridge._auto_recognition_pending.values():
        _emit_auto_recognition_result(bridge, candidate, 'cancelled')
    bridge._auto_recognition_pending.clear()
    bridge._invalidate_auto_record_confirmations()
