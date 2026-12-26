"""Connection adapter for error capture, investigation and user commands."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import uuid
from typing import Any

from background_tasks import is_active
from session import Session

log = logging.getLogger(__name__)


class DiagnosticRuntime:
    def install_diagnostic_events(self, report_exception) -> None:
        raw_emit = self.emit

        def emit_with_diagnostics(event: dict[str, Any]) -> None:
            payload = event
            diagnostic_id = None
            if isinstance(event, dict) and self._is_diagnostic_trigger(event):
                payload = dict(event)
                existing_id = event.get("diagnostic_id")
                if type(existing_id) is str:
                    try:
                        parsed_id = uuid.UUID(existing_id)
                        if str(parsed_id) == existing_id:
                            diagnostic_id = existing_id
                    except (ValueError, AttributeError, TypeError):
                        pass
                if diagnostic_id is None:
                    try:
                        diagnostic_id = self.capture_error_diagnostic(payload)
                        if diagnostic_id:
                            payload["diagnostic_id"] = diagnostic_id
                    except Exception as exc:
                        report_exception("error diagnostic capture failed", exc)
            raw_emit(payload)
            if diagnostic_id:
                self.schedule_captured_diagnostic(diagnostic_id)
                self.publish_diagnostic(diagnostic_id)

        self.emit = emit_with_diagnostics

    @staticmethod
    def _is_diagnostic_trigger(event: dict[str, Any]) -> bool:
        event_type = event.get("type")
        if event_type == "chat.error":
            return event.get("code") not in {"cancelled", "user_cancelled"}
        if event_type == "error":
            return event.get("code") not in {"cancelled", "user_cancelled"}
        if event_type == "tool.end":
            return event.get("ok") is False
        return event_type == "work-record.post-turn.result" and event.get("outcome") == "uncertain"

    def capture_error_diagnostic(
        self, event: dict[str, Any], *, exception: BaseException | None = None,
        origin: str | None = None, title: str | None = None,
    ) -> str | None:
        provider = self._session_provider
        session = provider() if callable(provider) else None
        if not isinstance(session, Session) or self._connection_closed.is_set():
            return None
        event_session_id = event.get("session_id")
        if type(event_session_id) is str and event_session_id != session.conversation_id:
            return None
        event_type = event.get("type", "error")
        if title is None:
            title = {
                "work-record.post-turn.result": "工作记录处理遇到问题",
                "chat.error": "并行聊天遇到问题",
                "tool.end": "工具调用遇到问题",
                "error": "本轮执行遇到问题",
            }.get(event_type, "应用遇到问题")
        if origin is None:
            origin = str(event.get("code") or event.get("tool") or event_type or "unknown")
        summary = event.get("message")
        if (type(summary) is not str or not summary.strip()) and type(event.get("summary")) is str:
            summary = event.get("summary")
        if type(summary) is not str or not summary.strip():
            summary = f"{title}，错误代码：{event.get('code') or '未提供'}"
        from error_diagnostics import DiagnosticStore, error_fingerprint

        store = DiagnosticStore(session)
        record = store.create(origin=origin, title=title, summary=summary,
                              event=event, exception=exception,
                              fingerprint=error_fingerprint(summary, event=event,
                                                           exception=exception, origin=origin))
        return record["diagnostic_id"]

    def schedule_captured_diagnostic(self, diagnostic_id: str) -> bool:
        """Start a captured incident at most once; user retry/ask use schedule_diagnostic directly."""
        provider = self._session_provider
        session = provider() if callable(provider) else None
        if not isinstance(session, Session):
            return False
        try:
            from error_diagnostics import DiagnosticStore
            store = DiagnosticStore(session)
            if not store.claim_auto_dispatch(diagnostic_id):
                return False
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
            return False
        started = self.schedule_diagnostic(diagnostic_id)
        if not started and not is_active("diagnostic", session.conversation_id, diagnostic_id):
            try:
                record = store.read(diagnostic_id)
                if record.get("status") == "running" and not record.get("diagnosis_failure"):
                    store.update(
                        diagnostic_id, status="failed",
                        diagnosis_failure="自动调查暂未启动；原始错误和现场已保存，可以从卡片重新启动调查。",
                    )
            except Exception:
                pass
        return started

    def emit_diagnostic_event(
        self, event: dict[str, Any], *, exception: BaseException | None = None,
        origin: str | None = None,
    ) -> str | None:
        """Attach the original exception to an observable failure before publishing it."""
        payload = dict(event)
        diagnostic_id = self.capture_error_diagnostic(payload, exception=exception, origin=origin)
        if diagnostic_id:
            payload["diagnostic_id"] = diagnostic_id
        self.emit(payload)
        return diagnostic_id

    def publish_diagnostic(self, diagnostic_id: str, session: Session | None = None) -> None:
        provider = self._session_provider
        bound = session or (provider() if callable(provider) else None)
        if not isinstance(bound, Session):
            return
        try:
            from error_diagnostics import DiagnosticStore, public_diagnostic
            record = DiagnosticStore(bound).read(diagnostic_id)
            self.emit({"type": "error-diagnostic.update", "session_id": bound.conversation_id,
                       "diagnostic": public_diagnostic(record)})
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
            return

    def emit_diagnostic_history(self, session: Session) -> None:
        try:
            from error_diagnostics import DiagnosticStore
            self.emit({"type": "error-diagnostic.list", "session_id": session.conversation_id,
                       "diagnostics": DiagnosticStore(session).list()})
        except (OSError, ValueError, RuntimeError):
            self.emit({"type": "error-diagnostic.list", "session_id": session.conversation_id,
                       "diagnostics": []})

    def bind_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._event_loop = loop

    def schedule_diagnostic(self, diagnostic_id: str, *, question: str = "") -> bool:
        loop = self._event_loop
        session = self._session_provider() if callable(self._session_provider) else None
        if (loop is None or loop.is_closed() or not isinstance(session, Session)
                or self._connection_closed.is_set()):
            return False
        from error_diagnostics import DiagnosticStore, run_investigation
        store = DiagnosticStore(session)
        job = self.background_tasks.try_start("diagnostic", session.conversation_id, diagnostic_id, binding=session)
        if job is None:
            return False

        def bound() -> bool:
            return (not self._connection_closed.is_set() and callable(self._session_provider)
                    and self._session_provider() is session and not job.cancel_event.is_set())

        def stop(status: str) -> None:
            try:
                store.update(diagnostic_id, status=status, diagnosis_failure=(
                    "调查已停止。" if status == "cancelled" else "调查未能启动或异常退出，现场已保存，可以重新调查。"))
                self.publish_diagnostic(diagnostic_id, session)
            except (OSError, ValueError, RuntimeError):
                log.exception("Cannot update diagnostic status")
            finally:
                job.finish(status)

        def run() -> None:
            try:
                if not bound():
                    stop("cancelled")
                    return
                run_investigation(session=session, paths=self.paths, diagnostic_id=diagnostic_id,
                                  emit=self.emit, cancel_event=job.cancel_event,
                                  set_client=lambda client: job.on_cancel(getattr(client, "cancel_current_request", None)),
                                  question=question)
                status = store.read(diagnostic_id)["status"]
                if status not in ("completed", "failed", "cancelled"):
                    stop("failed")
                    return
                job.finish("succeeded" if status == "completed" else status)
            except Exception:
                log.exception("Diagnostic worker failed")
                stop("cancelled" if job.cancel_event.is_set() else "failed")

        def start() -> None:
            try:
                if not bound():
                    stop("cancelled")
                    return
                loop.run_in_executor(None, run)
            except Exception:
                stop("failed")

        try:
            if not bound():
                job.finish("cancelled")
                return False
            store.update(diagnostic_id, status="running", diagnosis_failure="")
            loop.call_soon_threadsafe(start)
        except (RuntimeError, OSError, ValueError):
            stop("failed")
            return False
        return True

    def cancel_diagnostic(self, diagnostic_id: str, session_id: str) -> bool:
        session = self._session_provider() if callable(self._session_provider) else None
        job = self.background_tasks.get("diagnostic", session_id, diagnostic_id)
        return bool(job and job.binding is session and isinstance(session, Session)
                    and session.conversation_id == session_id and job.cancel())


def dispatch_diagnostic_command(
    message: dict[str, Any], repl: Any, bridge: Any, canonical_request_id,
) -> None:
    msg_type = message.get("type")
    request_id = message.get("request_id")
    diagnostic_id = message.get("diagnostic_id")
    session_id = message.get("session_id")
    session = getattr(repl, "session", None)
    allowed_keys = {"type", "request_id", "diagnostic_id", "session_id"}
    question = ""
    if msg_type == "error-diagnostic.ask":
        allowed_keys.add("question")
        question = message.get("question") if type(message.get("question")) is str else ""
    valid = (
        msg_type in ("error-diagnostic.retry", "error-diagnostic.ask", "error-diagnostic.cancel")
        and type(session) is Session
        and callable(bridge._session_provider) and bridge._session_provider() is session
        and set(message) == allowed_keys
        and canonical_request_id(request_id) is not None
        and type(diagnostic_id) is str
        and type(session_id) is str and session_id == session.conversation_id
        and (msg_type != "error-diagnostic.ask" or 0 < len(question.strip()) <= 3000)
        and (msg_type != "error-diagnostic.cancel" or not question)
    )
    state = "rejected"
    detail = "调查请求无效或不属于当前会话。"
    if valid:
        try:
            from error_diagnostics import DiagnosticStore
            store = DiagnosticStore(session)
            record = store.read(diagnostic_id)
            busy = is_active("diagnostic", session_id, diagnostic_id)
            if msg_type == "error-diagnostic.cancel":
                accepted = bridge.cancel_diagnostic(diagnostic_id, session_id)
                state = "cancel_requested" if accepted else "not_running"
                detail = "正在停止调查。" if accepted else "这条调查当前没有运行中的任务。"
            elif busy:
                state = "busy"
                detail = "这条调查仍在运行。"
            else:
                started = bridge.schedule_diagnostic(
                    diagnostic_id,
                    question=question.strip() if msg_type == "error-diagnostic.ask" else "",
                )
                if started:
                    if msg_type == "error-diagnostic.ask":
                        questions = record.get("questions") if type(record.get("questions")) is list else []
                        questions = [*questions, question.strip()][-12:]
                        store.update(diagnostic_id, questions=questions)
                    store.append(diagnostic_id, {
                        "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                        "text": ("用户要求继续核查：" + question.strip())
                        if msg_type == "error-diagnostic.ask" else "用户重新启动了这条错误调查。",
                    })
                state = "running" if started else "unavailable"
                detail = "调查已重新启动。" if started else "调查名额已占用或连接不可用，请稍后重试。"
                bridge.publish_diagnostic(diagnostic_id, session)
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
            state = "unavailable"
            detail = "找不到这条调查记录，或无法安全读取。"
    bridge.emit({"type": "error-diagnostic.command.result",
                 "request_id": request_id if type(request_id) is str else "",
                 "session_id": getattr(session, "conversation_id", ""),
                 "diagnostic_id": diagnostic_id if type(diagnostic_id) is str else "",
                 "state": state, "message": detail})
