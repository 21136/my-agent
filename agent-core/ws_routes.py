"""Explicit WebSocket routes. No dynamic method lookup from client input."""
from __future__ import annotations

from typing import Any

_WORK_RECORDS_OVERVIEW_QUERY = "work-records.overview.query"
_WORK_CARD_MESSAGE_TYPES = frozenset({
    "work-card.create", "work-card.get", "work-card.seen", "work-card.list",
    "work-card.trash", "work-card.restore", "work-card.purge",
    "work-card.result.view", "work-card.snapshot.view", "work-card.received", "work-card.receipt.continue",
})
_FIXED_HOST_E0_DISABLED_MESSAGES = frozenset(
    {
        "user.message",
        "command",
        "proposal.accept",
        "proposal.reject",
        "companion.sync",
        "user-memory.change", "user-memory.analyze", "user-memory.list",
        "work-record.capture",
        "work-card.create",
        "work-card.get",
        "work-card.seen",
        "work-card.list",
        "work-card.result.view",
        "work-card.snapshot.view",
    }
)


async def dispatch_protocol(handler: Any, msg_type: str, message: dict[str, Any],
                            repl: Any, bridge: Any, *, result_view_lease: object | None) -> bool:
    """Called after mode checks. True means consumed; turn results stay with the caller."""
    if msg_type in {"evolution.begin", "evolution.inspect", "evolution.stop"}:
        await handler._dispatch_evolution(message, repl, bridge)
        return True
    if msg_type == "evolution.scripted":
        await handler._dispatch_scripted_evolution(message, repl, bridge)
        return True
    if msg_type == "work-record.capture":
        await handler._dispatch_work_record_capture(message, repl, bridge)
        return True
    if msg_type == "work-records.schedule.dispatch":
        await handler._dispatch_work_records_schedule(message, repl, bridge)
        return True
    if msg_type == "work-record.control":
        await handler._dispatch_work_record_control(message, repl, bridge)
        return True

    if msg_type == _WORK_RECORDS_OVERVIEW_QUERY:
        await handler._dispatch_work_records_overview(message, repl, bridge)
        return True

    if msg_type == "work-card.receipt.continue":
        await handler._dispatch_work_card_receipt_continue(message, repl, bridge)
        return True

    if msg_type in _WORK_CARD_MESSAGE_TYPES:
        await handler._dispatch_work_card_protocol(
            message, repl, bridge, result_view_lease=result_view_lease,
        )
        return True

    if msg_type in {"file.stage", "file.unstage"}:
        await handler._dispatch_files(message, repl, bridge)
        return True
    if msg_type in {"user-memory.list", "user-memory.change", "user-memory.analyze", "memory.list", "proposal.accept", "proposal.reject"}:
        await handler._dispatch_memory(message, repl, bridge)
        return True
    if msg_type in {
        "session.list", "session.open", "session.create_sandbox", "session.refresh", "companion.sync",
        "session.set_model", "session.models", "session.set_turn_mode",
    }:
        await handler._dispatch_session_action(message, repl, bridge)
        return True
    if msg_type == "session.restart_today":
        await handler._dispatch_session_control(message, repl, bridge)
        return True

    if msg_type == "day_journal.summary.status":
        await handler._emit_day_journal_summary_status(repl, bridge, message)
        return True

    if msg_type == "day_journal.refresh_mechanical":
        await handler._handle_day_journal_refresh_mechanical(repl, bridge, message)
        return True

    if msg_type == "day_journal.suggest_summary":
        if bridge._turn_busy.is_set():
            handler._emit_ws_error(bridge, "回合进行中，结束后再生成项目摘要")
            return True
        request_id = message.get("request_id")
        ws_done = {"type": "day_journal.suggest_summary.done"}
        if request_id is not None:
            ws_done["request_id"] = request_id
        await handler._handle_day_journal_summary(
            "",
            repl,
            bridge,
            request_id=request_id,
            persist_user_question=False,
            ws_done=ws_done,
        )
        return True

    if msg_type.startswith("day_journal."):
        await handler._dispatch_day_journal(message, bridge)
        return True

    if msg_type.startswith("host_scope."):
        await handler._dispatch_host_scope(message, bridge)
        return True

    if msg_type == "providers.manage" or msg_type.startswith(("llm_keys.", "llm_role_models.")):
        if msg_type.startswith("llm_role_models."):
            changed = await handler._dispatch_llm_role_models(message, bridge)
        else:
            changed = await handler._dispatch_llm_keys(message, bridge)
        if changed is True and repl is not None:
            from context import session_memory_event
            bridge.emit(session_memory_event(repl.session, quick=True))
        return True

    if msg_type in {"web_search_preferences.get", "web_search_preferences.set"}:
        await handler._dispatch_web_search_preferences(message, bridge)
        return True

    if msg_type.startswith("approval_preferences."):
        await handler._dispatch_approval_preferences(message, bridge)
        return True

    if msg_type.startswith("services."):
        await handler._dispatch_services(message, bridge)
        return True

    if msg_type in {"terminal.list", "terminal.output", "terminal.close", "terminal.prune"}:
        await handler._dispatch_terminal(message, bridge)
        return True

    if msg_type in {"project.turn.diff", "project.turn.undo"}:
        await handler._dispatch_project_turn_file_change(message, repl, bridge)
        return True

    if msg_type.startswith("project.doc.view."):
        await handler._dispatch_project_doc_view(message, repl, bridge)
        return True

    if msg_type.startswith("project.doc."):
        await handler._dispatch_doc(message, repl, bridge)
        return True

    if msg_type.startswith("project."):
        await handler._dispatch_project(message, repl, bridge)
        return True

    return False
