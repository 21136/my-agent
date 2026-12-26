"""Safe sidecar tracing at the outbound LLM HTTP boundary; no payload logging."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import logging
import re
import time
import uuid

import httpx

from llm_incomplete_stream import host_internal_diag

_LOG = logging.getLogger('my_agent.sidecar')
_ROLES = {'main', 'parallel_chat', 'explore', 'implement', 'checker', 'project_worker',
          'active_work_router', 'work_record', 'diagnostic', 'background'}
_ROUTES = {'completion', 'confirmed_json', 'confirmed_batch', 'confirmed_tools'}
_EFFORTS = {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'}
_LABEL = re.compile(r'[a-zA-Z0-9_.:+/-]{1,100}', re.ASCII)
_OPAQUE_ID = re.compile(r'[a-zA-Z0-9_][a-zA-Z0-9_.:-]{7,127}', re.ASCII)


@dataclass(frozen=True)
class _Scope:
    role: str = 'background'
    correlation: str = '-'
    run: str = '-'
    cancel_event: object | None = None


_SCOPE: ContextVar[_Scope] = ContextVar('llm_model_request_scope', default=_Scope())


def _tag(value: object) -> str:
    if type(value) is str:
        try:
            parsed = uuid.UUID(value)
            if value in {str(parsed), parsed.hex}:
                return hashlib.sha256(str(parsed).encode('ascii')).hexdigest()[:12]
        except (ValueError, UnicodeEncodeError):
            pass
    return '-'


def log_model_stop_requested(run_id: str) -> None:
    run = _tag(run_id)
    if run != '-':
        _LOG.info('event=llm_stop_requested run=%s', run)


@contextmanager
def model_request_scope(role: str, request_id: str | None = None, *, run_id=None, cancel_event=None):
    """Children inherit the turn tags and cancellation unless explicitly re-bound."""
    previous = _SCOPE.get()
    token = _SCOPE.set(_Scope(
        role=role if role in _ROLES else 'background',
        correlation=previous.correlation if request_id is None else _tag(request_id),
        run=previous.run if run_id is None else _tag(run_id),
        cancel_event=previous.cancel_event if cancel_event is None else cancel_event,
    ))
    try:
        yield
    finally:
        _SCOPE.reset(token)


def scoped_model_cancelled() -> bool:
    event = _SCOPE.get().cancel_event
    return bool(event is not None and event.is_set())


def _safe_label(value: object) -> str:
    return value if type(value) is str and '://' not in value and _LABEL.fullmatch(value) else '-'


def _log_value(value: object) -> str:
    if type(value) is bool:
        return 'true' if value else 'false'
    if value is None:
        return '-'
    if type(value) is int:
        return str(value)
    if type(value) is float:
        return f'{value:g}'
    if type(value) is str and value and _LABEL.fullmatch(value.replace(' ', '_')):
        return value
    return '-'


def _log_text(value: object) -> str:
    if type(value) is not str or not value:
        return '-'
    text = ' '.join(value.split())
    if len(text) > 120:
        text = text[:120] + '…'
    return text.replace(' ', '_')


def log_incomplete_stream_diagnostics(
    scope: _Scope,
    attempt: str,
    *,
    http_status: int | None,
    upstream_id: str,
    diagnostics: dict[str, object],
) -> None:
    """Structured sidecar line for incomplete SSE (no content or secrets)."""
    text_fields = {'cause_message', 'wire_finish_reason', 'terminal_finish_reason', 'sse_event_ring'}
    fields = (
        ('incomplete_reason', diagnostics.get('incomplete_reason')),
        ('cause_type', diagnostics.get('cause_type')),
        ('cause_message', diagnostics.get('cause_message')),
        ('wire_finish_reason', diagnostics.get('wire_finish_reason')),
        ('terminal_finish_reason', diagnostics.get('terminal_finish_reason')),
        ('done_received', diagnostics.get('done_received')),
        ('tail_started', diagnostics.get('tail_started')),
        ('reader_end', diagnostics.get('reader_end')),
        ('tool_call_slots', diagnostics.get('tool_call_slots')),
        ('tool_calls_partial', diagnostics.get('tool_calls_partial')),
        ('content_chars', diagnostics.get('content_chars')),
        ('reasoning_chars', diagnostics.get('reasoning_chars')),
        ('first_delta_ms', diagnostics.get('first_delta_ms')),
        ('last_content_delta_ms', diagnostics.get('last_content_delta_ms')),
        ('last_reasoning_delta_ms', diagnostics.get('last_reasoning_delta_ms')),
        ('duration_ms', diagnostics.get('duration_ms')),
        ('timeout_sec', diagnostics.get('timeout_sec')),
        ('sse_event_ring', diagnostics.get('sse_event_ring')),
    )
    suffix = ' '.join(
        f'{name}={_log_text(value) if name in text_fields else _log_value(value)}'
        for name, value in fields
    )
    _LOG.info(
        'event=llm_stream_incomplete role=%s correlation=%s run=%s attempt=%s http_status=%s '
        'upstream_request_id=%s %s',
        scope.role, scope.correlation, scope.run, attempt,
        http_status if type(http_status) is int else '-',
        upstream_id, suffix,
    )


def incomplete_diagnostics_for_host(exc: BaseException) -> dict[str, object]:
    if type(exc).__name__ != 'LLMIncompleteStreamError':
        return {}
    diagnostics = getattr(exc, 'diagnostics', None)
    return host_internal_diag(diagnostics) if isinstance(diagnostics, dict) else {}


def _prompt_metrics(payload, paths, model):
    """Measure only system text at submission. Never log prompts, names or raw history."""
    try:
        import json
        from loader import load_persona_prompt, saved_companion_name
        system = '\n'.join(m['content'] for m in payload['messages']
                           if isinstance(m, dict) and m.get('role') == 'system'
                           and isinstance(m.get('content'), str))
        persona = load_persona_prompt(paths.evolve)
        name = saved_companion_name(paths.evolve)
        marker = '[当前对话身份] 你的当前搭档昵称是 ' + json.dumps(name, ensure_ascii=False) + '。'
        identity = ('match' if marker in system else 'mismatch') if name else 'unset'
        return (f' system_chars={len(system)} persona_loaded={int(bool(persona) and persona in system)}'
                f' nickname={identity} route_matches_prompt={int(("llm_model: " + model) in system.splitlines())}')
    except Exception:
        return ' prompt_metrics=unavailable'


@contextmanager
def trace_model_submission(client, entry, *, check_cancel, route='completion', payload=None, paths=None):
    """Log a submission at the HTTPX request hook, before entering the transport.

    A request started before cancellation can still be seen/finalized upstream.
    Record response headers separately (the body or SSE tail might never settle).
    """
    scope = _SCOPE.get()
    attempt = uuid.uuid4().hex[:16]
    thinking = payload.get('thinking') if type(payload) is dict else None
    effort = payload.get('reasoning_effort') if type(payload) is dict else None
    if effort is None and type(thinking) is dict:
        effort = thinking.get('reasoning_effort')
    effort = effort if type(effort) is str and effort in _EFFORTS else '-'
    model = _safe_label(entry.id)
    wire_model = _safe_label(entry.provider_model)
    vendor = _safe_label(entry.vendor)
    route = route if route in _ROUTES else 'completion'
    started_at = None
    wire_started = False
    status = None
    upstream_id = '-'
    upstream_header = '-'
    incomplete_diagnostics: dict[str, object] | None = None

    def emit(phase, outcome='-'):
        duration = max(0, int((time.monotonic() - started_at) * 1000))
        incomplete_suffix = ''
        if phase == 'started' and paths is not None and scope.role in {'main', 'parallel_chat'}:
            incomplete_suffix = _prompt_metrics(payload, paths, model)
        if phase == 'finished' and outcome == 'stream_incomplete' and isinstance(incomplete_diagnostics, dict):
            incomplete_suffix = (
                f' incomplete_reason={_log_value(incomplete_diagnostics.get("incomplete_reason"))}'
                f' cause_type={_log_value(incomplete_diagnostics.get("cause_type"))}'
                f' done_received={_log_value(incomplete_diagnostics.get("done_received"))}'
                f' reader_end={_log_value(incomplete_diagnostics.get("reader_end"))}'
                f' content_chars={_log_value(incomplete_diagnostics.get("content_chars"))}'
                f' last_content_delta_ms={_log_value(incomplete_diagnostics.get("last_content_delta_ms"))}'
                f' duration_ms={_log_value(incomplete_diagnostics.get("duration_ms"))}'
                f' timeout_sec={_log_value(incomplete_diagnostics.get("timeout_sec"))}'
            )
        _LOG.info('event=llm_submission phase=%s role=%s route=%s correlation=%s run=%s attempt=%s '
                  'vendor=%s model=%s wire_model=%s effort=%s duration_ms=%d http_status=%s '
                  'upstream_request_id=%s upstream_header=%s outcome=%s%s',
                  phase, scope.role, route, scope.correlation, scope.run, attempt, vendor, model, wire_model,
                  effort, duration, status or '-', upstream_id, upstream_header, outcome, incomplete_suffix)

    def before_request(_request=None):
        nonlocal started_at
        check_cancel()
        if started_at is None:
            started_at = time.monotonic()
            emit('started')
        if _request is not None:
            previous_trace = _request.extensions.get('trace')

            def trace_http_core(event, info):
                nonlocal wire_started
                if previous_trace is not None:
                    previous_trace(event, info)
                if event.endswith('.send_request_headers.started'):
                    check_cancel()  # Recheck after DNS/TCP/TLS, just before writing headers.
                    method = getattr(info.get('request'), 'method', None)
                    if method in (b'POST', 'POST') and not wire_started:
                        wire_started = True
                        emit('wire_started')
                elif event.endswith('.send_request_body.started'):
                    check_cancel()

            _request.extensions['trace'] = trace_http_core

    def observe_response(response):
        nonlocal status, upstream_id, upstream_header
        if status is not None:
            return
        code = getattr(response, 'status_code', None)
        if type(code) is int and 100 <= code <= 599:
            status = code
        headers = getattr(response, 'headers', None)
        if headers is not None:
            for name in ('x-request-id', 'request-id', 'x-amzn-requestid', 'x-ms-request-id'):
                opaque = headers.get(name)
                if type(opaque) is str and _OPAQUE_ID.fullmatch(opaque):
                    upstream_id, upstream_header = opaque, name
                    break
        if started_at is not None:
            emit('headers')

    hooks = getattr(client, 'event_hooks', None)
    real_hooks = isinstance(hooks, dict) and all(isinstance(hooks.get(k), list) for k in ('request', 'response'))
    if real_hooks:
        hooks['request'].append(before_request)
        hooks['response'].append(observe_response)
    outcome = 'ok'

    def cancel_outcome():
        return 'cancelled_in_flight' if wire_started or status is not None else 'cancelled_before_send'

    try:
        check_cancel()
        if not real_hooks:  # Also support in-process adapters without HTTPX hooks.
            before_request()
        yield observe_response
    except Exception as exc:
        name = type(exc).__name__
        if name == 'LLMCancelledError':
            outcome = cancel_outcome()
        elif isinstance(exc, httpx.TimeoutException) or name == 'LLMTimeoutError':
            outcome = 'timeout'
        elif isinstance(exc, httpx.HTTPError) or name == 'LLMNetworkError':
            outcome = 'transport_error'
        elif name == 'LLMIncompleteStreamError':
            outcome = 'stream_incomplete'
            held = getattr(exc, 'diagnostics', None)
            if isinstance(held, dict):
                incomplete_diagnostics = held
                if started_at is not None:
                    log_incomplete_stream_diagnostics(
                        scope, attempt, http_status=status, upstream_id=upstream_id, diagnostics=held,
                    )
        else:
            outcome = 'http_error' if status is not None and status >= 300 else 'response_error'
        if started_at is not None and not outcome.startswith('cancelled_'):
            try:
                check_cancel()
            except Exception as cancel_error:
                if type(cancel_error).__name__ == 'LLMCancelledError':
                    outcome = cancel_outcome()
        raise
    finally:
        if real_hooks:
            hooks['request'].remove(before_request)
            hooks['response'].remove(observe_response)
        if started_at is not None:
            if outcome == 'ok' and status is not None and status >= 300:
                outcome = 'http_error'
            emit('finished', outcome)
