"""Request/response adapters. No socket ownership or turn scheduling."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from sidecar_logging import log_sidecar_exception

if TYPE_CHECKING:
    from main import ConversationRepl
    from server import WsBridge


def _refresh_repl_project_binding(repl: ConversationRepl) -> None:
    """Keep the long-lived executor in sync with project controls changed by the UI."""
    repl.agent.executor.session.refresh_bound_project_meta()


class WsApiHandlers:
    """Adapters run on the session handler, which supplies paths and error reporting."""

    async def _dispatch_project_doc_view(
        self, message: dict[str, Any], repl: ConversationRepl, bridge: WsBridge,
    ) -> None:
        from project_doc_view import ProjectDocViewError

        msg_type = message.get("type")
        request_id = message.get("request_id")
        project_id = message.get("project_id")
        path = message.get("path")
        safe_request_id = request_id if type(request_id) is str and len(request_id) <= 128 else ""
        safe_project_id = project_id if type(project_id) is str and len(project_id) <= 128 else ""
        safe_path = path if type(path) is str and len(path) <= 1024 else ""
        def fail(code: str, text: str, current: dict[str, Any] | None = None) -> None:
            error: dict[str, Any] = {
                "type": "project.doc.view.error", "request_id": safe_request_id,
                "project_id": safe_project_id, "path": safe_path,
                "code": code, "message": text[:512],
            }
            if current is not None:
                error["current"] = {key: current[key] for key in ("mtime", "content_hash", "size") if key in current}
            bridge.emit(error)

        if (type(request_id) is not str or not request_id or len(request_id) > 128
                or type(project_id) is not str or not project_id or len(project_id) > 128):
            fail("invalid_request", "request_id and project_id are required")
            return
        store = bridge._project_doc_view_store
        try:
            if msg_type == "project.doc.view.authorize":
                authorization_epoch = store.epoch
                pid, root_identity = await asyncio.to_thread(store.check_project, project_id)
                session = repl.session
                session_id = getattr(session, "conversation_id", None)
                if (not callable(bridge._session_provider) or bridge._session_provider() is not session
                        or type(session_id) is not str or not session_id or bridge._connection_closed.is_set()):
                    raise ProjectDocViewError("当前连接或会话不可用", code="identity_mismatch")
                preview = (f"允许独立查看/编辑项目 Markdown 文档？\n项目：{pid}\n"
                           "仅允许查看、编辑已有 Markdown；不会切换或绑定当前会话。")
                choice = await asyncio.to_thread(bridge.confirm_fn, preview, False)
                if (choice != "y" or bridge._connection_closed.is_set()
                        or bridge._session_provider() is not session
                        or session.conversation_id != session_id
                        or store.epoch != authorization_epoch):
                    raise ProjectDocViewError("项目文档查看未获授权", code="permission_denied")
                pid_after, identity_after = await asyncio.to_thread(store.check_project, project_id)
                if pid_after != pid or identity_after != root_identity:
                    raise ProjectDocViewError("项目身份已变化，请重新授权", code="permission_denied")
                view_id = await asyncio.to_thread(
                    store.authorize, session, pid, approved=True, expected_identity=root_identity,
                    expected_epoch=authorization_epoch,
                )
                if (bridge._connection_closed.is_set() or bridge._session_provider() is not session):
                    store.revoke_all()
                    raise ProjectDocViewError("连接或会话已变化，请重新授权", code="identity_mismatch")
                store.validate(view_id, session, pid)
                bridge.emit({"type": "project.doc.view.authorized", "request_id": request_id,
                             "project_id": pid, "view_id": view_id})
                return

            if (bridge._connection_closed.is_set() or not callable(bridge._session_provider)
                    or bridge._session_provider() is not repl.session):
                raise ProjectDocViewError("当前连接或会话不可用", code="identity_mismatch")
            view_id = message.get("view_id")
            if msg_type == "project.doc.view.list":
                result = await asyncio.to_thread(store.list, view_id, repl.session, project_id, request_id=request_id)
            elif msg_type == "project.doc.view.read":
                result = await asyncio.to_thread(store.read, view_id, repl.session, project_id, path, request_id=request_id)
            elif msg_type == "project.doc.view.write":
                if "force" in message:
                    raise ProjectDocViewError("不支持强制覆盖", code="force_not_supported")
                result = await asyncio.to_thread(
                    store.write, view_id, repl.session, project_id, path, message.get("content"),
                    base_mtime=message.get("base_mtime"), base_hash=message.get("base_hash"),
                    request_id=request_id,
                )
            elif msg_type == "project.doc.view.close":
                result = await asyncio.to_thread(store.close, view_id, repl.session, project_id, request_id=request_id)
            else:
                raise ProjectDocViewError("unsupported operation", code="invalid_request")
            if msg_type != "project.doc.view.close":
                if (bridge._connection_closed.is_set() or bridge._session_provider() is not repl.session):
                    raise ProjectDocViewError("当前连接或会话不可用", code="identity_mismatch")
                store.validate(view_id, repl.session, project_id)
            bridge.emit(result)
        except ProjectDocViewError as exc:
            fail(exc.code, str(exc), exc.current)
        except Exception as exc:
            log_sidecar_exception("independent project document view failed", exc)
            fail("internal_error", "项目文档操作失败")

    async def _dispatch_doc(
        self,
        message: dict[str, Any],
        repl: ConversationRepl,
        bridge: WsBridge,
    ) -> None:
        from project_api import ProjectApiError, dispatch_doc_message

        try:
            payload = await asyncio.to_thread(
                dispatch_doc_message, repl.session, self.paths, message
            )
            _refresh_repl_project_binding(repl)
            if isinstance(payload, dict) and "_events" in payload:
                for event in payload["_events"]:
                    bridge.emit(event)
                return
            bridge.emit(payload)
        except ProjectApiError as exc:
            self._emit_ws_error(bridge, str(exc), exception=exc, origin="websocket_dispatch")

    async def _dispatch_project_turn_file_change(
        self, message: dict[str, Any], repl: ConversationRepl, bridge: WsBridge,
    ) -> None:
        from turn_file_history import (TurnFileHistoryError, turn_report, read_turn,
                                       check_undo_target, bound_internal_project_root)

        msg_type = message.get("type")
        request_id = message.get("request_id")
        session_id = message.get("session_id")
        turn_id = message.get("turn_id")
        session = repl.session
        response_type = "project.turn.diff.result" if msg_type == "project.turn.diff" else "project.turn.undo.result"
        base = {"type": response_type, "request_id": request_id, "session_id": session_id, "turn_id": turn_id}
        try:
            if (type(request_id) is not str or not request_id or len(request_id) > 128
                    or type(session_id) is not str or session_id != session.conversation_id
                    or not callable(bridge._session_provider) or bridge._session_provider() is not session
                    or bridge._connection_closed.is_set()
                    or type(turn_id) is not str or len(message) > 12):
                raise TurnFileHistoryError("invalid or stale session request")
            root = bound_internal_project_root(self.paths, session)
            agent = getattr(repl, "agent", None)
            if (agent is None or getattr(agent, "session", None) is not session
                    or getattr(agent, "executor", None) is None):
                raise TurnFileHistoryError("current Agent is not bound to the active Session")
            executor = agent.executor
            if (getattr(executor.session, "active_shell", "") != "project"
                    or getattr(executor.session, "project_id", "") != session.meta.project_id
                    or getattr(executor.session, "project_root", "").replace("\\", "/").strip("/")
                       != f"workspace/{session.meta.project_id}"):
                raise TurnFileHistoryError("Agent executor project binding is stale or noncanonical")
            if msg_type == "project.turn.diff":
                if set(message) != {"type", "request_id", "session_id", "turn_id"}:
                    raise TurnFileHistoryError("invalid diff request fields")
                report = await asyncio.to_thread(turn_report, session.session_dir, turn_id, root)
                bridge.emit({**base, **report})
                return
            if msg_type != "project.turn.undo" or set(message) - {"type", "request_id", "session_id", "turn_id", "path", "confirm"}:
                raise TurnFileHistoryError("invalid undo request fields")
            if message.get("confirm") is not True:
                raise TurnFileHistoryError("undo requires explicit confirm=true")
            files = await asyncio.to_thread(read_turn, session.session_dir, turn_id, root)
            path = message.get("path")
            if path is not None and type(path) is not str:
                raise TurnFileHistoryError("path must be a project-relative string")
            selected = [path] if path is not None else list(files)
            restored: list[str] = []
            conflicts: list[dict[str, str]] = []
            async def guarded_run(relative, record, arguments):
                # Confirmation may take minutes. Recheck after the executor gets approval.
                from turn_undo_guard import undo_precondition

                def unchanged():
                    try:
                        if (bridge._connection_closed.is_set() or bridge._session_provider() is not session
                                or repl.session is not session or repl.agent.executor is not executor
                                or bound_internal_project_root(self.paths, session) != root):
                            return False
                        check_undo_target(root, relative, record)
                        return True
                    except (OSError, ValueError, RuntimeError):
                        return False

                token = undo_precondition.set(unchanged)
                try:
                    return await asyncio.to_thread(executor.run, "run_evolved", arguments)
                finally:
                    undo_precondition.reset(token)

            for rel in selected:
                item = files.get(rel)
                if type(item) is not dict:
                    conflicts.append({"path": str(rel), "reason": "not_in_turn"})
                    continue
                try:
                    target, before = await asyncio.to_thread(check_undo_target, root, rel, item)
                except (OSError, TurnFileHistoryError) as exc:
                    conflicts.append({"path": rel, "reason": str(exc)[:160]})
                    continue
                tool_root = f"workspace/{session.meta.project_id}"
                if before is None:
                    # New files are soft-trashed with the existing guarded tool.
                    result = await guarded_run(rel, item, {
                        "tool_name": "move_to_trash", "arguments": {"path": f"{tool_root}/{rel}"},
                    })
                    target_missing = await asyncio.to_thread(lambda: not target.exists())
                    if result.ok and target_missing:
                        restored.append(rel)
                    else:
                        conflicts.append({"path": rel, "reason": "trash_denied_failed_or_postcheck_mismatch"})
                    continue
                try:
                    content = before.decode("utf-8")
                except UnicodeDecodeError:
                    conflicts.append({"path": rel, "reason": "binary_restore_not_supported_by_write_text"})
                    continue
                # Deleted files stay in agent-root _trash as a recovery copy. Restore
                # their saved contents into the still-bound project through write_text.
                write_arguments = {
                    "path": f"{tool_root}/{rel}", "content": content,
                    "on_conflict": "skip" if item.get("after_hash") is None else "overwrite",
                }
                if b"\r" in before:
                    write_arguments["preserve_newlines"] = True
                result = await guarded_run(rel, item, {
                    "tool_name": "write_text", "arguments": write_arguments,
                })
                def readback() -> bytes | None:
                    try:
                        return target.read_bytes() if target.is_file() else None
                    except OSError:
                        return None
                actual = await asyncio.to_thread(readback)
                if result.ok and actual == before:
                    restored.append(rel)
                else:
                    conflicts.append({"path": rel, "reason": "write_denied_failed_or_postcheck_mismatch"})
            bridge.emit({**base, **({"path": path} if path is not None else {}),
                         "restored": restored, "conflicts": conflicts, "ok": not conflicts})
        except (TurnFileHistoryError, OSError, ValueError, RuntimeError) as exc:
            bridge.emit({**base, "ok": False, "error": str(exc)[:256], "files": [],
                         "restored": [], "conflicts": []})

    async def _dispatch_project(
        self,
        message: dict[str, Any],
        repl: ConversationRepl,
        bridge: WsBridge,
    ) -> None:
        from project_api import ProjectApiError, dispatch_project_message

        try:
            payload = await asyncio.to_thread(
                dispatch_project_message,
                repl.session,
                self.paths,
                message,
            )
            if isinstance(payload, dict) and "_events" in payload:
                if "_session" in payload:
                    repl.session = payload["_session"]
                    repl._rebind_agent()
                _refresh_repl_project_binding(repl)
                if message.get("type") == "project.switch":
                    done = next(
                        (event for event in payload["_events"]
                         if isinstance(event, dict) and event.get("type") == "project.switch.done"),
                        None,
                    )
                    await asyncio.to_thread(
                        self._record_project_switch_for_connection,
                        bridge,
                        repl.session,
                        done,
                        lambda text: bridge.emit({"type": "notice", "text": text}),
                    )
                for event in payload["_events"]:
                    bridge.emit(event)
                return
            _refresh_repl_project_binding(repl)
            bridge.emit(payload)
        except ProjectApiError as exc:
            self._emit_ws_error(bridge, str(exc))
        except Exception as exc:
            log_sidecar_exception("project dispatch failed", exc)
            self._emit_ws_error(bridge, f"project request failed: {exc}")

    async def _dispatch_session_control(
        self,
        message: dict[str, Any],
        repl: ConversationRepl,
        bridge: WsBridge,
    ) -> None:
        from session_api import SessionApiError, dispatch_session_message

        try:
            payload = await asyncio.to_thread(
                dispatch_session_message,
                repl.session,
                self.paths,
                message,
            )
            if isinstance(payload, dict) and "_events" in payload:
                if "_session" in payload:
                    repl.session = payload["_session"]
                    repl._rebind_agent()
                _refresh_repl_project_binding(repl)
                for event in payload["_events"]:
                    bridge.emit(event)
                bridge.emit_session_state(repl.session)
                return
            bridge.emit(payload)
        except SessionApiError as exc:
            self._emit_ws_error(bridge, str(exc))
        except Exception as exc:
            log_sidecar_exception("session control dispatch failed", exc)
            self._emit_ws_error(bridge, f"session request failed: {exc}")

    async def _emit_day_journal_summary_status(
        self,
        repl: ConversationRepl,
        bridge: WsBridge,
        message: dict[str, Any],
    ) -> None:
        from day_journal import DayJournal
        from day_journal.day_journal_project_summary import evaluate_summary_readiness

        journal = self.project_boundary_journal
        if journal is None:
            journal = DayJournal(self.paths.data / "day-journal")
        result = await asyncio.to_thread(evaluate_summary_readiness, repl.session, journal)
        payload = {"type": "day_journal.summary.status", **result}
        request_id = message.get("request_id")
        if request_id is not None:
            payload["request_id"] = request_id
        bridge.emit(payload)

    async def _handle_day_journal_refresh_mechanical(
        self,
        repl: ConversationRepl,
        bridge: WsBridge,
        message: dict[str, Any],
    ) -> None:
        from day_journal.day_journal_compact import refresh_mechanical_day_summary
        from day_journal.day_journal_directory import build_directory_payload

        result = await asyncio.to_thread(refresh_mechanical_day_summary, repl.session, self.paths)
        payload = {
            "type": "day_journal.refresh_mechanical.done",
            "ok": bool(result.get("updated")),
            **result,
        }
        request_id = message.get("request_id")
        if request_id is not None:
            payload["request_id"] = request_id
        bridge.emit(payload)
        directory = await asyncio.to_thread(
            build_directory_payload,
            self.paths.data / "day-journal",
        )
        bridge.emit(directory)

    async def _dispatch_day_journal(
        self,
        message: dict[str, Any],
        bridge: WsBridge,
    ) -> None:
        from day_journal.day_journal_api import DayJournalApiError, dispatch_day_journal_message

        try:
            payload = await asyncio.to_thread(dispatch_day_journal_message, self.paths, message)
            bridge.emit(payload)
        except DayJournalApiError as exc:
            self._emit_ws_error(bridge, str(exc))
        except Exception as exc:
            log_sidecar_exception("day journal dispatch failed", exc)
            self._emit_ws_error(bridge, f"day journal request failed: {exc}")

    async def _dispatch_host_scope(
        self,
        message: dict[str, Any],
        bridge: WsBridge,
    ) -> None:
        from host_scope import HostScopeConfigError
        from host_scope_api import dispatch_host_scope_message

        try:
            payload = await asyncio.to_thread(
                dispatch_host_scope_message,
                self.paths,
                message,
            )
            bridge.emit(payload)
        except HostScopeConfigError as exc:
            self._emit_ws_error(bridge, str(exc))

    async def _dispatch_llm_role_models(
        self,
        message: dict[str, Any],
        bridge: WsBridge,
    ) -> bool:
        from llm_role_model_preferences import LlmRoleModelPreferenceError, dispatch_llm_role_models_message

        try:
            payloads = await asyncio.to_thread(
                dispatch_llm_role_models_message,
                self.paths,
                message,
            )
            for payload in payloads:
                # A failed set must finish the UI's pending request, not look
                # like an unsolicited state refresh.
                if (message.get("type") == "llm_role_models.set"
                        and payload.get("type") == "llm_role_models.state"
                        and payload.get("status") == "rejected"):
                    payload = {**payload, "type": "llm_role_models.done"}
                bridge.emit(payload)
            return message.get("role") == "main" and any(p.get("type") == "llm_role_models.done" and p.get("status") == "ok" for p in payloads)
        except LlmRoleModelPreferenceError as exc:
            bridge.emit({"type": "llm_role_models.done", "status": "rejected", "message": str(exc)})
            return False

    async def _dispatch_web_search_preferences(self, message: dict[str, Any], bridge: WsBridge) -> None:
        from web_search_preferences import dispatch_search_preferences

        bridge.emit(await asyncio.to_thread(dispatch_search_preferences, self.paths, message))

    async def _dispatch_approval_preferences(
        self,
        message: dict[str, Any],
        bridge: WsBridge,
    ) -> None:
        from approval_preferences import ApprovalPreferenceError, dispatch_approval_preferences_message

        if message.get("type") == "approval_preferences.set":
            from approval_preferences import load_approval_preferences, load_saved_approval_mode

            bridge.emit({
                "type": "approval_preferences.done",
                "status": "rejected",
                "approval_mode": load_approval_preferences(self.paths),
                "saved_approval_mode": load_saved_approval_mode(self.paths),
                "available_modes": ["manual", "auto", "full"],
                "message": "审批设置写入仅允许可信 Electron 主进程控制接口",
            })
            return
        try:
            payloads = await asyncio.to_thread(
                dispatch_approval_preferences_message, self.paths, message,
            )
            for payload in payloads:
                bridge.emit(payload)
        except ApprovalPreferenceError as exc:
            from approval_preferences import load_approval_preferences, load_saved_approval_mode

            bridge.emit({
                "type": "approval_preferences.done",
                "status": "rejected",
                "approval_mode": load_approval_preferences(self.paths),
                "saved_approval_mode": load_saved_approval_mode(self.paths),
                "available_modes": ["manual", "auto", "full"],
                "message": str(exc),
            })

    async def _dispatch_llm_keys(
        self,
        message: dict[str, Any],
        bridge: WsBridge,
    ) -> bool:
        from llm_models_api import dispatch_llm_keys_message
        from llm_secrets import LlmSecretsError

        try:
            payloads = await asyncio.to_thread(
                dispatch_llm_keys_message,
                self.paths,
                message,
            )
            for payload in payloads:
                bridge.emit(payload)
            return message.get("action") in ("save", "delete") and any(p.get("saved_id") or p.get("type") == "session.models" for p in payloads)
        except LlmSecretsError as exc:
            self._emit_ws_error(bridge, str(exc))
            return False

    async def _dispatch_services(
        self,
        message: dict[str, Any],
        bridge: WsBridge,
    ) -> None:
        from services_api import ServicesApiError, dispatch_services_message

        try:
            payload = await asyncio.to_thread(
                dispatch_services_message,
                self.paths,
                message,
            )
            bridge.emit(payload)
        except ServicesApiError as exc:
            self._emit_ws_error(bridge, str(exc))

    async def _dispatch_terminal(
        self,
        message: dict[str, Any],
        bridge: WsBridge,
    ) -> None:
        from terminal_api import TerminalApiError, dispatch_terminal_message

        try:
            payload = await asyncio.to_thread(
                dispatch_terminal_message,
                self.paths,
                message,
                confirm_fn=bridge.confirm_fn,
            )
            bridge.emit(payload)
        except TerminalApiError as exc:
            message_type = message.get("type")
            done_type = {
                "terminal.output": "terminal.output.done",
                "terminal.close": "terminal.close.done",
            }.get(message_type, "terminal.list.done")
            payload: dict[str, Any] = {
                "type": done_type,
                "ok": False,
                "error": str(exc),
            }
            if done_type == "terminal.list.done":
                payload["sessions"] = []
            if done_type == "terminal.output.done":
                payload.update(
                    {
                        "output": "",
                        "cursor": 0,
                        "next_cursor": 0,
                        "cursor_reset": False,
                        "truncated": False,
                    }
                )
            request_id = message.get("request_id")
            if isinstance(request_id, str) and request_id.strip():
                payload["request_id"] = request_id.strip()
            session_id = message.get("session_id")
            if isinstance(session_id, str) and session_id.strip():
                payload["session_id"] = session_id.strip()
            bridge.emit(payload)
