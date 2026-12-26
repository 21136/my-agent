"""Work overviews, card actions, and scoped dialogue and work-record recall."""
from __future__ import annotations

from copy import copy
import hashlib
import json
import re
from typing import Any, Callable

from agent_turn_types import TurnResult
from llm_client import LLMClient
from session import Session
from tools.schema import ToolErrorCode, ToolResult, tool_fail, tool_ok
from agent_work_queries import (
    _is_explicit_work_card_lookup,
    _is_explicit_work_record_lookup,
    _is_explicit_all_projects_work_overview,
    _resolve_semantic_project_names,
    _explicit_project_overview_selection,
    _explicit_current_batch_project_overview,
    _is_explicit_current_project_overview,
)

WORK_RECORD_RECALL_CONFIRM_EVENT_MAX_BYTES = 768 * 1024


class WorkQueryHandlers:
    """Handle local queries on the same Agent session as the main conversation."""

    def _run_semantic_work_overview(self, user_text: str, recognizer: Any) -> TurnResult:
        """Treat model classification as untrusted scope hints, never as consent."""
        session = self.session
        action = "uncertain"
        selection = None
        try:
            from multi_project_luna_intent import IntentCandidate, _ALL, _CURRENT
            candidate = recognizer(user_text)
            store = getattr(self.work_record_recall_controller, "_store", None)
            if (self.session is not session or getattr(store, "_session", None) is not session
                    or type(candidate) is not IntentCandidate or type(candidate.intent) is not str
                    or type(candidate.project_names) is not tuple):
                raise ValueError("invalid or stale candidate")
            names = candidate.project_names
            if candidate.intent == "all" and not names and _ALL.search(user_text):
                action = "all"
            elif candidate.intent == "current" and not names and _CURRENT.search(user_text):
                action = "current"
            elif candidate.intent == "selected":
                resolved = _resolve_semantic_project_names(session, names, user_text)
                if resolved is not None:
                    action = "selected"
                    selection = "、".join(resolved)
        except Exception:
            pass
        # Keep local read/confirmation exceptions outside the classifier handler:
        # a failure after reading must never be described as a no-read outcome.
        if action == "all":
            return self._run_all_projects_work_overview(user_text)
        if action == "selected":
            return self._run_all_projects_work_overview(user_text, selection=selection)
        if action == "current":
            # An explicit singular project reference is scoped to the current
            # Session, not to every mapped project. Generic current work may span
            # multiple projects and therefore retains the confirmed overview path.
            singular_scope = any(marker in user_text for marker in (
                "当前会话", "本会话", "这个项目", "当前项目", "本项目",
            ))
            if not singular_scope:
                try:
                    from multi_project_work_records import _read_project_sessions
                    mapping = _read_project_sessions(session.paths)
                except Exception:
                    mapping = {}
                if len(mapping) > 1:
                    return self._run_all_projects_work_overview(user_text)
            return self._run_current_work_overview(user_text)
        # The recognizer may have sent the query after its own confirmation, so
        # do not claim no outbound. Never echo candidate or provider diagnostics.
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        reply = "未能安全确定工作概况范围；请提供与本地项目目录名完全一致且唯一的项目名称，或提供准确项目 ID。未读取工作记录，也未执行任务。"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0,
                          finish_reason="work_record_overview_uncertain",
                          turn_intent="recall", total_tool_rounds=0)

    def _run_all_projects_work_overview(self, user_text: str, *, selection: str | None = None) -> TurnResult:
        """One explicitly requested overview, delegated to the confirmed local reader."""
        session = self.session
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        try:
            from paths import read_agent_state_payload
            from project_mode import normalize_project_id
            from project_switch import PROJECT_SESSIONS_KEY, read_project_sessions

            store = getattr(self.work_record_recall_controller, "_store", None)
            confirm_fn = getattr(self.executor, "confirm_fn", None)
            if store is None or getattr(store, "_session", None) is not session or not callable(confirm_fn):
                raise ValueError("unbound overview or confirmation unavailable")
            # The established reader drops malformed entries; compare to the raw
            # index so that partial enumeration cannot be presented as all projects.
            try:
                raw = read_agent_state_payload(session.paths).get(PROJECT_SESSIONS_KEY)
                mapping = read_project_sessions(session.paths)
                valid_index = (isinstance(raw, dict) and bool(mapping) and raw == mapping
                               and all(normalize_project_id(pid) == pid for pid in mapping))
            except Exception:
                valid_index = False
                mapping = {}
            if not valid_index:
                reply = "未找到或无法核对项目会话索引；请先核对项目范围，未读取项目工作记录。"
            else:
                selected = sorted(mapping) if selection is None else [part.strip() for part in re.split(r"[、,，]", selection)]
                invalid_selection = selection is not None and (
                    not selected or len(selected) > 6 or len(set(selected)) != len(selected)
                    or any(not re.fullmatch(r"[a-z][a-z0-9-]*", pid) or pid not in mapping for pid in selected)
                )
                if invalid_selection:
                    reply = "无法确认所选项目；请用准确的项目名称，选择不重复且不超过 6 个已映射项目。未读取项目工作记录。"
                elif len(selected) > 6:
                    reply = "项目会话索引超过 6 个项目，未读取项目工作记录。请选不超过 6 个项目，例如：查看项目 alpha、beta 的工作概况（请换成准确的项目名称）。"
                else:
                    from multi_project_work_records import render_selected_projects_overview

                    overview = render_selected_projects_overview(session, selected, confirm_fn)
                    if not isinstance(overview, str) or not overview.strip():
                        raise ValueError("overview renderer returned no text")
                    reply = overview.strip()
        except Exception:
            # Confirmation/reader failures can happen after reads; do not claim
            # that no read occurred and never fall through to ordinary execution.
            reply = "多项目工作概况暂时未能安全核对；未调用 Agent 执行，也未自动重试。"
        reply += "\n\n隐私提示：本问答会进入当前对话历史，后续对话模型可能读取。"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0,
                          finish_reason="multi_project_work_record_overview",
                          turn_intent="recall", total_tool_rounds=0)

    def _run_current_batch_project_overview(self, user_text: str, project_id: str) -> TurnResult:
        """Render one exact project from this Session's bound scope or trusted batch."""
        session = self.session
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        try:
            from work_records_overview import render_current_batch_project_overview

            overview = render_current_batch_project_overview(session, project_id)
            if not isinstance(overview, str) or not overview.strip():
                raise ValueError("overview renderer returned no text")
            reply = "范围提示：仅依据当前会话的可信项目批次；未读取其他会话。\n" + overview.strip()
        except Exception:
            reply = "所询项目未能在当前会话可信记录中安全核对；未读取其他会话或调用 Agent 执行。"
        reply += "\n\n隐私提示：本问答会进入当前对话历史，后续对话模型可能读取。"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                          finish_reason="current_batch_project_work_record_overview", turn_intent="recall")
    def _run_current_project_overview(self, user_text: str) -> TurnResult:
        """Read this exact, host-bound project Session without querying the model."""
        session = self.session
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        try:
            from paths import read_agent_state_payload
            from project_mode import normalize_project_id
            from project_switch import PROJECT_SESSIONS_KEY, read_project_sessions

            store = getattr(self.work_record_recall_controller, "_store", None)
            project_id = getattr(getattr(session, "meta", None), "project_id", "")
            raw_mapping = read_agent_state_payload(session.paths).get(PROJECT_SESSIONS_KEY)
            mapping = read_project_sessions(session.paths)
            if (store is None or getattr(store, "_session", None) is not session
                    or not isinstance(project_id, str) or not project_id
                    or normalize_project_id(project_id) != project_id
                    or getattr(store, "_bound_project_id", None) != project_id
                    or type(raw_mapping) is not dict or raw_mapping != mapping
                    or mapping.get(project_id) != session.conversation_id):
                reply = "当前会话未绑定到可核对的当前项目；未读取其他会话或工作记录。"
            else:
                from work_records_overview import render_project_work_records_overview
                reply = render_project_work_records_overview(session, project_id)
        except Exception:
            reply = "当前项目工作概况暂时未能安全核对；未调用 Agent 执行，也未自动重试。"
        reply += "\n\n隐私提示：本问答会进入当前对话历史，后续对话模型可能读取。"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                          finish_reason="current_project_work_record_overview", turn_intent="recall")

    def _run_current_work_overview(self, user_text: str) -> TurnResult:
        """Return a read-only current-Session overview without invoking the Agent."""
        session = self.session
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        reply = self._render_local_work_overview(session)
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0, finish_reason="work_record_overview",
                          turn_intent="recall", total_tool_rounds=0)

    @staticmethod
    def _render_local_work_overview(session: Session) -> str:
        try:
            from work_records_overview import render_work_records_overview

            overview = render_work_records_overview(session)
            if not isinstance(overview, str) or not overview.strip():
                raise ValueError("overview renderer returned no text")
            reply = "范围提示：以下仅覆盖当前会话，不代表所有项目。\n" + overview.strip()
        except Exception:
            # Do not expose storage, session, or renderer diagnostics; never fall
            # through to the Agent or retry after a failed local overview.
            reply = "当前会话的工作概况暂时未能查清；未调用 Agent 执行，也未自动重试。"
        return reply + "\n\n隐私提示：本问答会进入当前对话历史，后续对话模型可能读取。"

    def _run_semantic_linked_project_card_refresh(self, user_text: str) -> TurnResult:
        """Interpret only explicit card freshness candidates; interpretation grants no access."""
        from linked_project_refresh_intent import parse_refresh_candidate
        from multi_project_work_record_bindings import ConversationWorkRecordBindings
        session = self.session
        chosen = None
        try:
            namespace = ConversationWorkRecordBindings(session)
            def identity():
                return tuple(sorted((r["project_id"], r["binding_id"], r["source_session_id"])
                                    for r in namespace.list_bindings()
                                    if type(r.get("project_session_copy")) is dict))
            before = identity()
            candidates = tuple(sorted({r[0] for r in before}))
            recognizer = self.project_card_refresh_recognizer
            if (self.session is session and 1 <= len(candidates) <= 6 and callable(recognizer)
                    and all(sum(row[0] == project for row in before) == 1 for project in candidates)):
                proposed = recognizer(session.conversation_id, user_text, candidates)
                candidate_json = json.dumps({"intent": "refresh", "project_id": proposed}, ensure_ascii=False)
                if (self.session is session and not self.cancel_event.is_set() and identity() == before):
                    chosen = parse_refresh_candidate(candidate_json, user_text, candidates)
        except Exception:
            chosen = None
        if chosen is not None:
            return self._run_linked_project_card_refresh(user_text, chosen)
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        reply = "未能安全确定要刷新的项目和来源；请明确一个项目 ID。未读取来源记录或执行任务。"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                          finish_reason="linked_project_card_refresh_uncertain", turn_intent="recall")

    def _run_linked_project_card_refresh(self, user_text: str, project_id: str) -> TurnResult:
        """Refresh a previously confirmed source scope without invoking a worker or model."""
        from uuid import UUID, NAMESPACE_URL, uuid5
        session = self.session
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        reply = "未能安全刷新指定来源会话工作卡；未派工、未假定卡片已送达。"
        try:
            from multi_project_work_record_authorization import authorize_project_record_sources
            from multi_project_work_record_bindings import ConversationWorkRecordBindings
            from multi_project_work_records import _read_project_sessions
            binding = self._project_worker_live_binding
            confirm = getattr(self.executor, "confirm_fn", None)
            host = self.project_worker_host
            if binding is None or not callable(confirm) or host is None:
                raise ValueError("missing host turn")
            run_id, epoch = binding[:2]
            def current(candidate=session, candidate_run=run_id, candidate_epoch=epoch):
                return (self.session is session and candidate is session and candidate_run == run_id
                        and candidate_epoch == epoch and not self.cancel_event.is_set()
                        and self._project_worker_live_binding is binding
                        and self._live_worker_parent() == (run_id, epoch))
            if not current():
                raise ValueError("stale host turn")
            namespace = ConversationWorkRecordBindings(session)
            candidates = [row for row in namespace.list_bindings()
                          if row["project_id"] == project_id and type(row.get("project_session_copy")) is dict]
            if len(candidates) != 1:
                reply = ("当前会话存在多个可能的来源副本，无法唯一选择；请先明确需要的来源。"
                         "目前不能安全选择其中一项，未读取来源、未派工。"
                         if len(candidates) > 1 else
                         "当前会话没有可唯一核对的已确认来源副本；请先明确并确认来源，未读取来源、未派工。")
                raise ValueError("source copy missing or ambiguous")
            original = candidates[0]
            prior = original["project_session_copy"]["snapshot"]
            ids = [fact["binding_id"] for fact in prior["worker_facts"]]
            def ask(preview, _allow=False):
                if not current():
                    return "n"
                result = host._serialized_confirm(confirm, self.cancel_event, preview, False)
                return result if current() else "n"
            sources = authorize_project_record_sources(
                session, [project_id], confirm_fn=ask, cancel_event=self.cancel_event)
            source = sources[project_id]
            if source.store.session_id != original["source_session_id"] or not current():
                raise ValueError("authorized source changed")
            canonical_run = str(UUID(run_id))
            refresh_id = str(uuid5(NAMESPACE_URL,
                f"my-agent-refresh-turn:{session.conversation_id}:{UUID(run_id).hex}:{epoch}:{original['binding_id']}"))
            options = dict(project_id=project_id, binding_ids=ids, source=source, refresh_id=refresh_id,
                           refresh_run_id=canonical_run, refresh_turn_epoch=epoch)
            preview = namespace.prepare_project_session_refresh(**options)
            text = ("LINKED_PROJECT_SESSION_REFRESH_CONFIRM\n"
                    "是否将以下指定来源 Session 的当前项目事项、要求及状态复制保存到当前会话？"
                    "这是单个授权来源的快照，不是项目全部历史，也不保证当前映射；会保留旧卡，"
                    "不授权未来重读或源写入，不重新执行；保存后仅待发布，不表示已送达或验证通过。\n"
                    + json.dumps(preview, ensure_ascii=False, indent=2))
            if len(text.encode("utf-8")) > 65536:
                raise ValueError("confirmation preview exceeds safe limit")
            if ask(text) != "y":
                reply = "未确认刷新；没有创建新副本或重新派工。"
            else:
                def commit_live(candidate, candidate_run, candidate_epoch):
                    try:
                        return (current(candidate, candidate_run, candidate_epoch)
                                and _read_project_sessions(session.paths).get(project_id) == source.store.session_id)
                    except Exception:
                        return False
                namespace.prepare_project_session_refresh(**options, expected=preview, commit=True, is_current=commit_live)
                reply = "已保存指定来源会话快照和待发布意图；未确认卡片送达，未重新派工，也不代表项目全部历史或验证通过。"
        except Exception:
            pass
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                          finish_reason="linked_project_card_refresh", turn_intent="recall")

    def _run_work_card_receipt_continue(self, user_text: str) -> TurnResult:
        session = self.session
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        try:
            operation = getattr(self, "work_card_receipt_continue_fn", None)
            result = operation(session) if callable(operation) else None
            if type(result) is not dict or result.get("status") not in {"ok", "partial"}:
                raise ValueError("receipt continuation unavailable")
            queued = result["queued_count"]
            pending = result["pending_count"]
            deferred = result["deferred_count"]
            legacy = result["legacy_untracked_count"]
            if any(type(value) is not int or value < 0 for value in (queued, pending, deferred, legacy)) or queued > 5:
                raise ValueError("invalid continuation result")
            reply = f"本次排队 {queued} 张工作卡，不代表客户端已接收。"
            if result.get("has_more") is True:
                reply += "尚有可继续处理的卡片；如需再处理一批，请再次提出。"
            else:
                reply += "本连接当前没有更多可继续排队的卡片。"
            reply += f"当前共 {pending} 条尚未确认接收（包括已排队项）；已延后 {deferred} 条、旧记录无接收追踪 {legacy} 条；不自动重发。"
            if result.get("status") == "partial":
                reply += "本次部分操作未完成或已取消；未排队项仍待核实。"
        except Exception:
            reply = "未能安全继续恢复工作卡片；没有假定卡片已接收，请稍后核实。"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                          finish_reason="work_card_receipt_continue", turn_intent="recall")

    def _finish_work_card_intent_stop(self, session: Session, user_text: str, *, cancelled: bool) -> TurnResult:
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        if cancelled:
            reply = ("工作卡意图分类已取消或未完成；本条原文仅记录在当前会话，未据此读取候选或执行操作。"
                     "分类请求可能已发出，不自动重试。")
            reason = "work_card_intent_cancelled"
        else:
            reply = ("工作卡意图识别外发已拒绝；本条原文仅记录在当前会话，未发送候选卡片、"
                     "未读取候选或执行操作。")
            reason = "work_card_intent_declined"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                          finish_reason=reason, turn_intent="recall")

    def _run_semantic_work_card_intent(self, user_text: str) -> TurnResult | None:
        """Classify only locally screened card-history requests before early recall routing.

        A pure-recall result still needs the independent candidate-disclosure confirmation
        in _run_work_card_recall. Other classifications continue through the original turn
        path with the untouched message.
        """
        session = self.session
        intent = "uncertain"
        try:
            from work_card_intent import eligible_work_card_intent_question, classify_work_card_intent
            if not eligible_work_card_intent_question(user_text):
                return None
            if self.cancel_event.is_set():
                intent = "cancelled"
            else:
                from llm_client import LLMClient
                controller = self.work_record_recall_controller
                store = getattr(controller, "_store", None)
                matcher = getattr(controller, "_semantic_matcher", None)
                client = getattr(matcher, "_client", None)
                confirm = getattr(self.executor, "confirm_fn", None)
                method = getattr(client, "chat_confirmed_json", None)
                if (type(client) is not LLMClient
                        or getattr(method, "__func__", None) is not LLMClient.chat_confirmed_json
                        or client.paths != session.paths or getattr(store, "_session", None) is not session
                        or not callable(confirm)):
                    intent = "unavailable"
                else:
                    client.set_cancel_event(self.cancel_event)

                    def still_bound() -> bool:
                        return (self.session is session and not self.cancel_event.is_set()
                                and self.work_record_recall_controller is controller
                                and getattr(controller, "_store", None) is store
                                and getattr(controller, "_semantic_matcher", None) is matcher
                                and getattr(matcher, "_client", None) is client
                                and getattr(self.executor, "confirm_fn", None) is confirm
                                and getattr(store, "_session", None) is session
                                and client.paths == session.paths)

                    def confirm_intent(preview: str, allow_all: bool) -> str:
                        if allow_all is not False or not still_bound():
                            return "n"
                        choice = confirm(
                            "工作卡意图识别外发确认：仅发送本条原文给 0x567 gpt-6-luna 分类；"
                            "不发送候选卡片或记录内容。纯回查仍需另一次候选内容确认；分类不授权执行。\n精确请求预览：\n"
                            + preview, False)
                        return choice if still_bound() else "n"

                    intent = classify_work_card_intent(
                        client, session.conversation_id, user_text, confirm_intent, binding_check=still_bound)
        except Exception:
            # Classifier/configuration failure must not consume or rewrite the turn.
            intent = "uncertain"

        if self.session is not session:
            session.ensure_messages_loaded()
            session.turn_intent = "recall"
            session.append_message({"role": "user", "content": user_text})
            reply = "意图识别期间会话已切换；本条原文留在原会话，本次未读取候选或执行操作。请在目标会话重新发送。"
            session.append_message({"role": "assistant", "content": reply})
            return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                              finish_reason="work_card_intent_context_switched", turn_intent="recall")
        if self.cancel_event.is_set() or intent == "cancelled":
            return self._finish_work_card_intent_stop(session, user_text, cancelled=True)
        if intent == "declined":
            return self._finish_work_card_intent_stop(session, user_text, cancelled=False)
        if intent == "recall_only":
            # Model output cannot override either local execution detection or a separately
            # classified follow-on clause (classify_turn gives recall references precedence).
            from work_card_intent import has_follow_on_action
            if not has_follow_on_action(user_text):
                return self._run_work_card_recall(user_text, expected_session=session)
        # contains_action / other / uncertain and locally execution-classified text
        # preserve the original normal turn. Refusal/cancellation never falls through.
        return None


    def _run_work_card_recall(
        self, user_text: str, *, expected_session: Session | None = None,
    ) -> TurnResult:
        """Recall saved cards read-only within the exact captured Session."""
        session = expected_session if expected_session is not None else self.session
        controller = self.work_record_recall_controller
        matcher = getattr(controller, "_semantic_matcher", None)
        recall_client = getattr(matcher, "_client", None)
        try:
            from llm_client import LLMClient
            if type(recall_client) is LLMClient:
                recall_client.set_cancel_event(self.cancel_event)
        except Exception:
            pass
        if self.session is not session:
            session.ensure_messages_loaded()
            session.turn_intent = "recall"
            session.append_message({"role": "user", "content": user_text})
            reply = "回查期间会话已切换；原文保留在发起会话，本次未读取候选或执行操作。请在目标会话重新发送。"
            session.append_message({"role": "assistant", "content": reply})
            return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                              finish_reason="work_card_intent_context_switched", turn_intent="recall")
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        self._work_card_reference_intent = None
        self.work_card_reference_intent = None
        reply = self._work_card_recall_reply(user_text, session)
        reference_intent = self._work_card_reference_intent
        reply += "\n\n隐私提示：本问答会进入当前对话历史，后续对话模型可能读取。"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(assistant_text=reply, tool_rounds=0, total_tool_rounds=0,
                          finish_reason="work_card_recall", turn_intent="recall",
                          work_card_reference_intent=reference_intent)

    def _work_card_recall_reply(self, user_text: str, session: Session) -> str:
        failure = "本次当前会话工作卡回查未完成，不能判断是否存在匹配卡片；不会自动重试。"
        try:
            from work_card_ledger import WorkCardLedger
            from work_card_recall import (prepare_recall, execute_recall, single_confirmation_event_bytes,
                                          prepare_batch_recall, execute_batch_recall)
            import work_card_recall as card_recall
            from work_records import WorkRecordStore

            controller = self.work_record_recall_controller
            store = getattr(controller, "_store", None)
            matcher = getattr(controller, "_semantic_matcher", None)
            client = getattr(matcher, "_client", None)
            confirm = getattr(self.executor, "confirm_fn", None)
            # Only the real confirmed transport is authorized here; ordinary chat
            # and arbitrary duck-typed providers cannot establish preview provenance.
            method = getattr(client, "chat_confirmed_json", None)
            if (self.session is not session or type(store) is not WorkRecordStore
                    or store._session is not session or type(client) is not LLMClient
                    or getattr(method, "__func__", None) is not LLMClient.chat_confirmed_json
                    or client.paths != session.paths or not callable(confirm)):
                return failure
            ledger = WorkCardLedger(session, store)
            entries = ledger.list_cards()
            prepared = prepare_recall(ledger, entries, user_text)
            confirmation_size = single_confirmation_event_bytes(prepared) if prepared.status == "ready" else None
            if prepared.status == "ready" and confirmation_size is None:
                return failure
            use_batch = (prepared.status == "incomplete" and prepared.reason == "budget_exceeded") or (
                prepared.status == "ready" and confirmation_size > card_recall.MAX_CONFIRM_EVENT_BYTES)
            if prepared.status != "ready" and not use_batch:
                return failure

            batch_confirm = getattr(self, "work_card_batch_confirm_fn", None) if use_batch else None
            if use_batch and batch_confirm is not None and not callable(batch_confirm):
                return failure

            def still_bound() -> bool:
                return (self.session is session and self.work_record_recall_controller is controller
                        and getattr(controller, "_store", None) is store
                        and getattr(controller, "_semantic_matcher", None) is matcher
                        and getattr(matcher, "_client", None) is client
                        and getattr(self.executor, "confirm_fn", None) is confirm
                        and (not use_batch or getattr(self, "work_card_batch_confirm_fn", None) is batch_confirm)
                        and not self.cancel_event.is_set()
                        and store._session is session and client.paths == session.paths)

            def confirm_bound(preview: str, allow_all: bool) -> str:
                if not still_bound():
                    return "n"
                if use_batch and batch_confirm is not None:
                    choice = batch_confirm(preview, allow_all, session=session)
                else:
                    choice = confirm(preview, allow_all)
                if not still_bound():
                    return "n"
                return choice

            if use_batch:
                batch_method = getattr(client, "chat_confirmed_json_batch", None)
                if getattr(batch_method, "__func__", None) is not LLMClient.chat_confirmed_json_batch:
                    return failure
                batch = prepare_batch_recall(ledger, entries, user_text)
                if batch.status != "ready" or not still_bound():
                    return failure
                batch_count = len(json.loads(batch.preview_json)["provider_payloads"])
                self._emit_turn_event({"type": "turn.notice", "level": "info", "text":
                    f"工作卡回查将分 {batch_count} 批，最多 {batch_count} 次模型请求，可能产生费用；"
                    "实际费用未知。一次确认授权全部批次，请核对完整预览。"})
                result = execute_batch_recall(ledger, batch, client, confirm_bound,
                                              host_binding_check=still_bound)
            else:
                result = execute_recall(ledger, prepared, client, confirm_bound)
            if use_batch and (result.status == "incomplete" or not still_bound()):
                attempted = result.attempted_batches
                remaining = result.remaining_batches
                if (type(attempted) is int and type(remaining) is int and attempted >= 0
                        and remaining >= 0 and attempted + remaining == batch_count):
                    counts = f"已尝试 {attempted} 批，未尝试 {remaining} 批。"
                    if attempted:
                        counts += "已尝试批次可能已发送，结果可能未知。"
                    return failure + " " + counts
                return failure + " 发送情况无法确认。"
            if not still_bound() or result.status not in {"match", "ambiguous", "candidates"}:
                return failure
            if not result.records:
                return failure
            if result.status == "ambiguous" or (result.status == "candidates" and len(result.records) > 1):
                # Bound the chat response, not the model's complete candidate set.
                # Titles are display-only; IDs remain intact for disambiguation.
                limit = 5
                rows = []
                for record in result.records[:limit]:
                    snapshot = record["snapshot"]
                    independent = snapshot.get("kind") == "independent"
                    cards = [snapshot.get("card")] if independent else snapshot.get("cards", [])
                    first = cards[0] if cards else {}
                    title = first.get("title", "") if isinstance(first, dict) else ""
                    title = " ".join(title.split()) if isinstance(title, str) else ""
                    if len(title) > 100:
                        title = title[:100] + "…"
                    rows.append(json.dumps({
                        "card_id": record["card_id"], "saved_at": record["saved_at"],
                        "scope": "独立事项" if independent else "项目",
                        "首事项标题": title,
                    }, ensure_ascii=False, sort_keys=True))
                total = len(result.records)
                return (f"当前会话有 {total} 张可能相关的历史工作卡，不能确定唯一匹配；"
                        f"仅展示 {len(rows)} 张候选元信息，未展示 {total - len(rows)} 张。\n"
                        + "\n".join(rows) +
                        "\n这里不提供卡片选择操作；可补充更具体的描述重新发起回查，"
                        "如需外发将再次确认。" + ("批量识别不保证语义查全。" if use_batch else ""))
            # Render the locally re-read ledger record, never its internal JSON.
            try:
                if len(result.records) != 1:
                    raise ValueError("invalid match cardinality")
                from work_card_text import render_work_card_text
                card_text = render_work_card_text(result.records[0])
                if type(card_text) is not str or not card_text.strip():
                    raise ValueError("empty card text")
            except Exception:
                return "可能相关的历史工作卡无法安全呈现；未标记已读，也不会自动重试。"
            prepare_reference = getattr(self, "work_card_reference_intent_fn", None)
            if result.status == "match" and callable(prepare_reference):
                try:
                    intent = prepare_reference(session, result)
                    if intent is not None:
                        self._work_card_reference_intent = intent
                        self.work_card_reference_intent = intent
                except Exception:
                    # Intent preparation must not invalidate the confirmed local recall.
                    pass
            return ("当前会话找到一张可能相关的历史快照候选：\n" + card_text +
                    ("\n批量识别不保证语义查全，也不表示这是唯一相关卡片。" if use_batch else ""))
        except Exception:
            # The request may already have been sent; do not claim otherwise or
            # include exception text, which can contain private provider data.
            return failure

    def _current_dialogue_recall_answer(
        self, session: Session, user_text: str, question_index: int,
    ) -> tuple[str, str]:
        """Use the existing confirmed matcher on this exact Session and persisted query."""
        controller = self.work_record_recall_controller
        matcher = getattr(controller, "_semantic_matcher", None)
        confirm_fn = getattr(self.executor, "confirm_fn", None)
        batch_confirm_method = getattr(self, "work_card_batch_confirm_fn", None)

        def still_bound() -> bool:
            return bool(
                self.session is session
                and self.work_record_recall_controller is controller
                and getattr(controller, "_semantic_matcher", None) is matcher
                and getattr(self.executor, "confirm_fn", None) is confirm_fn
                and getattr(self, "work_card_batch_confirm_fn", None) is batch_confirm_method
                and not self.cancel_event.is_set()
            )

        def confirm_batch(preview: str) -> bool:
            if not callable(batch_confirm_method) or not still_bound():
                return False
            try:
                choice = batch_confirm_method(preview, False, session=session)
            except Exception:
                return False
            return type(choice) is str and choice == "y" and still_bound()

        try:
            from dialogue_recall import recall_current_dialogue
            confirm = None
            if callable(confirm_fn):
                confirm = lambda preview: (
                    still_bound() and confirm_fn(preview, False) == "y" and still_bound()
                )
            recalled = recall_current_dialogue(
                session,
                user_text,
                matcher=matcher,
                confirm=confirm,
                confirm_batch=confirm_batch if callable(batch_confirm_method) else None,
                current_session=lambda: session if still_bound() else None,
                exclude_message_index=question_index,
            )
            status, answer = recalled.status, recalled.answer
        except Exception:
            status = "error"
            answer = "当前对话回查未能安全完成；本次问题已保留，请补充线索后重试。"
        answer += "\n\n隐私提示：本问答会保存在当前对话历史，后续模型对话可能读取。"
        return status, answer

    def _dispatch_current_dialogue_recall_tool(self, arguments: dict[str, Any]) -> ToolResult:
        """Terminal, host-bound dispatch; retrieved history is never fed to another model call."""
        tool_name = "recall_current_dialogue"
        if type(arguments) is not dict or arguments:
            return tool_fail(tool_name, ToolErrorCode.VALIDATION_ERROR, "tool accepts no model-supplied query or scope")
        context = self._active_current_dialogue_recall_context
        if (not self._dialogue_recall_tool_enabled() or type(context) is not tuple
                or len(context) != 3):
            return tool_ok(tool_name, {
                "status": "unavailable",
                "answer": "当前没有可核验的本会话回查入口；未读取或发送历史。",
            })
        session, user_text, question_index = context
        if (session is not self.session or type(user_text) is not str
                or type(question_index) is not int or self.cancel_event.is_set()):
            return tool_ok(tool_name, {
                "status": "stale_session",
                "answer": "当前会话已变化或本轮已停止；未继续回查。",
            })
        try:
            from turn_intent import classify_turn
            if (classify_turn(user_text) in {"execute", "plan", "requirements"}
                    or _is_explicit_work_card_lookup(user_text)
                    or _is_explicit_work_record_lookup(user_text)
                    or _is_explicit_all_projects_work_overview(user_text)
                    or _is_explicit_current_project_overview(user_text)
                    or _explicit_project_overview_selection(user_text) is not None
                    or _explicit_current_batch_project_overview(user_text) is not None):
                return tool_ok(tool_name, {
                    "status": "unsupported_scope",
                    "answer": "该请求属于工作记录、工作卡、项目范围或执行路径；本工具只回查当前对话原文，未读取其他来源。",
                })
            session.ensure_messages_loaded()
            if (not session._messages_fully_loaded or session._messages_corrupt
                    or session._messages_unpersisted or question_index >= len(session.messages)
                    or session.messages[question_index] != {"role": "user", "content": user_text}):
                return tool_ok(tool_name, {
                    "status": "incomplete",
                    "answer": "当前问题或 Session 历史无法核验；未读取或发送不完整历史。",
                })
        except Exception:
            return tool_ok(tool_name, {
                "status": "unavailable",
                "answer": "当前 Session 范围无法安全核验；未读取或发送历史。",
            })

        status, answer = self._current_dialogue_recall_answer(session, user_text, question_index)
        if self.session is not session or self.cancel_event.is_set():
            status = "stale_session"
            answer = "当前会话已变化或本轮已停止；回查结果未采用。"
        return tool_ok(tool_name, {
            "status": status, "answer": answer, "session_id": session.conversation_id,
        })

    def _run_current_dialogue_recall(
        self, user_text: str, *,
        on_external_user_message_persisted: Callable[[Session], None] | None = None,
    ) -> TurnResult:
        """Persist the query first, then recall only from its prior same-Session messages."""
        session = self.session
        try:
            session.ensure_messages_loaded()
            if session._messages_corrupt or not session._messages_fully_loaded:
                raise ValueError("session messages incomplete")
            session.turn_intent = "recall"
            question_index = len(session.messages)
            session.append_message_durable({"role": "user", "content": user_text})
        except Exception:
            reply = "本次回顾问题未能可靠写入当前对话；未启动原文回查。"
            return TurnResult(assistant_text=reply, tool_rounds=0,
                              finish_reason="dialogue_recall_question_persist_failed",
                              turn_intent="recall", total_tool_rounds=0)
        from turn_intent import user_message_has_attachment_block
        has_attachments = user_message_has_attachment_block(user_text)
        if not has_attachments and callable(on_external_user_message_persisted) and self.session is session:
            try:
                on_external_user_message_persisted(session)
            except Exception:
                # Receipt delivery is observational; it must not retry or alter the turn.
                pass
        if has_attachments:
            reply = "对话回查不处理附件。请单独发送回查问题，附件未发送给模型。"
        elif self.cancel_event.is_set():
            reply = "本次对话回查已取消。"
        elif self.session is session and self._dialogue_recall_tool_enabled():
            _status, reply = self._current_dialogue_recall_answer(session, user_text, question_index)
        else:
            reply = "模型 client 类型、确认传输方法或当前 Session paths 绑定无法核验；未读取或发送对话原文。"
        if self.session is session:
            session.append_message({"role": "assistant", "content": reply})
        else:
            reply = "当前会话已切换；原问题保留在原会话，本次回查结果未写入新会话。"
            session.append_message({"role": "assistant", "content": reply})
        return TurnResult(
            assistant_text=reply,
            tool_rounds=0,
            finish_reason="dialogue_recall",
            turn_intent="recall",
            total_tool_rounds=0,
        )

    def _run_work_record_recall(self, user_text: str) -> TurnResult:
        """Run one explicitly enabled, locally confirmed, read-only recall turn.

        The confirmation preview includes the exact Luna messages plus every current
        candidate title/requirement. WsBridge's per-request request_id binds the
        approval to that preview; the complete session-bound record snapshot is
        rechecked before sending. This is an experiment, not an automatic policy.
        """
        session = self.session
        session.ensure_messages_loaded()
        session.turn_intent = "recall"
        session.append_message({"role": "user", "content": user_text})
        reply = self._work_record_recall_reply(user_text)
        reply += "\n\n" + "\u9690\u79c1\u63d0\u793a\uff1a\u672c\u95ee\u7b54\u4f1a\u4fdd\u5b58\u5230\u5f53\u524d\u5bf9\u8bdd\u5386\u53f2\uff0c\u540e\u7eed\u5bf9\u8bdd\u6a21\u578b\u53ef\u80fd\u8bfb\u53d6\u3002"
        session.append_message({"role": "assistant", "content": reply})
        return TurnResult(
            assistant_text=reply,
            tool_rounds=0,
            finish_reason="work_record_recall",
            turn_intent="recall",
            total_tool_rounds=0,
        )

    def _work_record_recall_reply(self, user_text: str) -> str:
        controller = self.work_record_recall_controller
        store = getattr(controller, "_store", None)
        matcher = getattr(controller, "_semantic_matcher", None)
        session = self.session
        confirm_fn = getattr(self.executor, "confirm_fn", None)
        try:
            # Fail closed before opening the store if this run cannot request a
            # fresh, request_id-correlated confirmation through the existing bridge.
            if not callable(confirm_fn):
                return "\u672c\u6b21\u56de\u67e5\u6ca1\u6709\u53ef\u7528\u7684\u5916\u53d1\u786e\u8ba4\u901a\u9053\uff0c\u672a\u8bfb\u53d6\u6216\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            if store is None or getattr(store, "_session", None) is not session:
                return "\u672c\u6b21\u56de\u67e5\u7684\u4f1a\u8bdd\u7ed1\u5b9a\u65e0\u6548\uff0c\u672a\u8bfb\u53d6\u6216\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            from work_records_experiment import WorkRecordExperimentController, build_semantic_excerpt
            from work_records_luna_recall import (
                EXPECTED_PROVIDER_MODEL,
                EXPECTED_VENDOR,
                MODEL_ID,
                WorkRecordsLunaRecall,
                get_registry as get_recall_registry,
                request_fits_budget,
            )
            from work_records_semantic import SearchResult, WorkRecordCandidate

            # Only the known adapter has a reproducible exact provider-message
            # representation. An opaque matcher cannot safely show what it will send.
            if (type(controller) is not WorkRecordExperimentController
                    or type(matcher) is not WorkRecordsLunaRecall
                    or type(matcher).match is not WorkRecordsLunaRecall.match):
                return "\u65e0\u6cd5\u5b89\u5168\u5c55\u793a\u672c\u6b21\u56de\u67e5\u7684\u5b8c\u6574\u5916\u53d1\u5185\u5bb9\uff0c\u5df2\u505c\u6b62\uff1b\u672a\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            conversation_id = session.conversation_id
            items = store.list_items()
            candidate_disclosure: list[dict[str, Any]] = []
            candidates = []
            disclosed_text_bytes = 0
            provider_text_bytes = 0
            excerpt_policy = getattr(controller, "_semantic_excerpt_policy", None)
            for item in items:
                if not isinstance(item, dict):
                    return "\u5f53\u524d\u4f1a\u8bdd\u8bb0\u5f55\u683c\u5f0f\u5f02\u5e38\uff0c\u56de\u67e5\u672a\u5b8c\u6210\uff1b\u8fd9\u4e0d\u4ee3\u8868\u76f8\u5173\u5de5\u4f5c\u6ca1\u6709\u53d1\u751f\u3002"
                record_id, title = item.get("item_id"), item.get("title")
                requirements = item.get("requirements", [])
                if (not isinstance(record_id, str) or not isinstance(title, str)
                        or not isinstance(requirements, list)
                        or any(not isinstance(req, dict) or not isinstance(req.get("text"), str)
                               for req in requirements)):
                    return "\u5f53\u524d\u4f1a\u8bdd\u8bb0\u5f55\u683c\u5f0f\u5f02\u5e38\uff0c\u56de\u67e5\u672a\u5b8c\u6210\uff1b\u8fd9\u4e0d\u4ee3\u8868\u76f8\u5173\u5de5\u4f5c\u6ca1\u6709\u53d1\u751f\u3002"
                if not title.strip():
                    return "\u5f53\u524d\u4f1a\u8bdd\u5b58\u5728\u5f02\u5e38\u65e7\u5de5\u4f5c\u8bb0\u5f55\uff0c\u65e0\u6cd5\u53ef\u9760\u8bc6\u522b\uff1b\u56de\u67e5\u6682\u4e0d\u53ef\u7528\uff0c\u539f\u8bb0\u5f55\u672a\u5220\u9664\u3002"
                requirement_texts = tuple(req["text"] for req in requirements)
                if excerpt_policy is None:
                    # The canonical JSON excerpt contains the exact raw values after
                    # decoding; string-substring checks are invalid for escaped fields.
                    excerpt = build_semantic_excerpt(title, requirement_texts)
                else:
                    excerpt = excerpt_policy(title, requirement_texts)
                    if (not isinstance(excerpt, str)
                            or any(text and text not in excerpt for text in requirement_texts)):
                        return "\u65e0\u6cd5\u5b89\u5168\u5c55\u793a\u672c\u6b21\u56de\u67e5\u7684\u5b8c\u6574\u5916\u53d1\u5185\u5bb9\uff0c\u5df2\u505c\u6b62\uff1b\u672a\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
                # These raw text fields occur in both the user-visible disclosure and
                # provider payload. Reject once their guaranteed UTF-8 lower bound already
                # exceeds the event budget, before duplicating huge content into previews.
                disclosed_text_bytes += len(title.encode("utf-8")) + sum(
                    len(text.encode("utf-8")) for text in requirement_texts
                )
                provider_text_bytes += len(title.encode("utf-8")) + len(excerpt.encode("utf-8"))
                if disclosed_text_bytes + provider_text_bytes > WORK_RECORD_RECALL_CONFIRM_EVENT_MAX_BYTES:
                    return "\u672c\u6b21\u5916\u53d1\u786e\u8ba4\u8f7d\u8377\u8d85\u8fc7\u5b89\u5168\u4e0a\u9650\uff0c\u5df2\u505c\u6b62\uff1b\u672a\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
                candidate_disclosure.append({"id": record_id, "title": title, "requirements": list(requirement_texts)})
                candidates.append(WorkRecordCandidate(
                    record_id=record_id,
                    title=title,
                    excerpt=excerpt,
                    session_id=conversation_id,
                ))
            validated = matcher._validate_candidates(tuple(candidates))
            if validated is None:
                return "\u5f53\u524d\u4f1a\u8bdd\u5019\u9009\u65e0\u6cd5\u5b89\u5168\u6838\u9a8c\uff0c\u56de\u67e5\u672a\u5b8c\u6210\uff1b\u672a\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            messages = matcher._messages(user_text, validated)
            # Match the recognizer's real request budget before asking for consent, so
            # approval is never requested for a payload the adapter will later refuse.
            try:
                client_paths = getattr(matcher._client, "paths", None)
                registry = get_recall_registry(client_paths) if client_paths is not None else get_recall_registry()
                entry = registry.get(MODEL_ID)
                provider_limit = getattr(entry, "max_input_tokens", None)
                if (entry is None or getattr(entry, "id", None) != MODEL_ID
                        or getattr(entry, "vendor", None) != EXPECTED_VENDOR
                        or getattr(entry, "provider_model", None) != EXPECTED_PROVIDER_MODEL
                        or not isinstance(provider_limit, int) or provider_limit <= 0):
                    return "\u65e0\u6cd5\u9a8c\u8bc1\u5f53\u524d\u56de\u67e5\u6a21\u578b\u9884\u7b97\uff0c\u672a\u8bf7\u6c42\u5916\u53d1\u786e\u8ba4\u6216\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
                if not request_fits_budget(
                    messages, input_budget=matcher._input_budget, provider_limit=provider_limit,
                    output_reserve_tokens=matcher._output_reserve,
                ):
                    return "\u5f53\u524d\u5b8c\u6574\u5019\u9009\u8d85\u51fa\u56de\u67e5\u9884\u7b97\uff0c\u672a\u8bf7\u6c42\u5916\u53d1\u786e\u8ba4\u6216\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\uff1b\u8bf7\u7f29\u5c0f\u5f53\u524d\u4f1a\u8bdd\u8bb0\u5f55\u8303\u56f4\u3002"
            except Exception:
                return "\u65e0\u6cd5\u9a8c\u8bc1\u5f53\u524d\u56de\u67e5\u6a21\u578b\u9884\u7b97\uff0c\u672a\u8bf7\u6c42\u5916\u53d1\u786e\u8ba4\u6216\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            snapshot = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            snapshot_digest = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
            preview = json.dumps({
                "purpose": "\u4ec5\u672c\u6b21\u5f53\u524d\u4f1a\u8bdd\u5de5\u4f5c\u8bb0\u5f55\u8bed\u4e49\u56de\u67e5\uff1b\u6279\u51c6\u4ec5\u6388\u6743\u4e0b\u65b9\u5b8c\u6574\u5185\u5bb9",
                "history_disclosure": "\u672c\u95ee\u7b54\u4f1a\u4fdd\u5b58\u5230\u5f53\u524d\u5bf9\u8bdd\u5386\u53f2\uff0c\u540e\u7eed\u5bf9\u8bdd\u6a21\u578b\u53ef\u80fd\u8bfb\u53d6\u3002",
                "target_session_id": conversation_id,
                "record_snapshot_sha256": snapshot_digest,
                "candidate_disclosure": candidate_disclosure,
                "exact_provider_messages": messages,
            }, ensure_ascii=False, indent=2)
            # Bound the complete UTF-8 WebSocket event, not a character-count proxy.
            # This is a 768 KiB event budget, with headroom relative to the ordinary
            # server's 1 MiB max_size default (which is an inbound limit, not an outbound
            # guarantee). Managed 64 KiB transports are not covered by this limit.
            confirmation_event = json.dumps({
                "type": "confirm.request",
                "request_id": "0" * 36,
                "preview": preview,
                "allow_approve_all": False,
                "run_id": "0" * 36,
            }, ensure_ascii=False)
            if (
                len(confirmation_event.encode("utf-8"))
                > WORK_RECORD_RECALL_CONFIRM_EVENT_MAX_BYTES
            ):
                return "\u672c\u6b21\u5916\u53d1\u786e\u8ba4\u8f7d\u8377\u8d85\u8fc7\u5b89\u5168\u4e0a\u9650\uff0c\u5df2\u505c\u6b62\uff1b\u672a\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            try:
                choice = confirm_fn(preview, False)
            except Exception:
                return "\u5916\u53d1\u786e\u8ba4\u672a\u5b8c\u6210\uff0c\u672a\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            if not isinstance(choice, str) or choice.strip().casefold() not in {"y", "yes"}:
                return "\u672c\u6b21\u56de\u67e5\u672a\u83b7\u5916\u53d1\u6388\u6743\uff0c\u672a\u53d1\u9001\u6216\u8bfb\u53d6\u5176\u4ed6\u4f1a\u8bdd\u8bb0\u5f55\u3002"
            # No confirmation reuse: both the live Session binding and every byte-level
            # record field must still match what was displayed before making the call.
            if (self.session is not session or session.conversation_id != conversation_id
                    or getattr(store, "_session", None) is not session
                    or getattr(controller, "_store", None) is not store
                    or getattr(controller, "_semantic_matcher", None) is not matcher):
                return "\u786e\u8ba4\u540e\u4f1a\u8bdd\u7ed1\u5b9a\u53d1\u751f\u53d8\u5316\uff0c\u5df2\u505c\u6b62\uff1b\u672a\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            current_items = store.list_items()
            current_snapshot = json.dumps(current_items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if hashlib.sha256(current_snapshot.encode("utf-8")).hexdigest() != snapshot_digest:
                return "\u786e\u8ba4\u540e\u5f53\u524d\u4f1a\u8bdd\u8bb0\u5f55\u53d1\u751f\u53d8\u5316\uff0c\u5df2\u505c\u6b62\uff1b\u8bf7\u91cd\u65b0\u53d1\u8d77\u56de\u67e5\u5e76\u786e\u8ba4\u6700\u65b0\u5185\u5bb9\u3002"
            if self.session is not session or session.conversation_id != conversation_id:
                return "\u786e\u8ba4\u540e\u4f1a\u8bdd\u7ed1\u5b9a\u53d1\u751f\u53d8\u5316\uff0c\u5df2\u505c\u6b62\uff1b\u672a\u53d1\u9001\u5de5\u4f5c\u8bb0\u5f55\u3002"
            class _ConfirmedMatcher:
                def match(_self, question: str, prepared: Any) -> Any:
                    rows = tuple(prepared)
                    checked_rows = matcher._validate_candidates(rows)
                    if (question != user_text or checked_rows is None
                            or matcher._messages(question, checked_rows) != messages):
                        return SearchResult("error", scope="current_session")
                    return matcher.match(question, rows)

            # Run the existing ID-verifying controller against a shallow copy whose
            # matcher refuses any post-confirmation payload drift. Do not mutate the
            # injected controller shared with other turns.
            approved_controller = copy(controller)
            approved_controller._semantic_matcher = _ConfirmedMatcher()
            result = approved_controller._semantic_recall(user_text, items, include_result_details=True)
            if store.list_items() != items:
                return "\u786e\u8ba4\u540e\u5f53\u524d\u4f1a\u8bdd\u8bb0\u5f55\u53d1\u751f\u53d8\u5316\uff0c\u56de\u67e5\u7ed3\u679c\u672a\u91c7\u7528\u3002"
            return result.reply if isinstance(getattr(result, "reply", None), str) else (
                "\u5f53\u524d\u4f1a\u8bdd\u5de5\u4f5c\u8bb0\u5f55\u56de\u67e5\u672a\u80fd\u5b8c\u6210\uff1b\u8fd9\u4e0d\u4ee3\u8868\u76f8\u5173\u5de5\u4f5c\u6ca1\u6709\u53d1\u751f\u3002"
            )
        except Exception:
            # Deliberately omit exception text: it may include user or provider content.
            return "\u5f53\u524d\u4f1a\u8bdd\u5de5\u4f5c\u8bb0\u5f55\u56de\u67e5\u672a\u80fd\u5b8c\u6210\uff1b\u8fd9\u4e0d\u4ee3\u8868\u76f8\u5173\u5de5\u4f5c\u6ca1\u6709\u53d1\u751f\u3002"
