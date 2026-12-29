"""Context budget + digest compression (RUNTIME.md §8, TASKS T-208)."""

from __future__ import annotations

import json
import base64
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable
from typing import Any, Protocol

_AGENT_CORE = Path(__file__).resolve().parent
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from agent import has_anchor_message
from digest_format import DIGEST_SECTION_HEADER, active_digest_text, digest_section_header
from llm_client import LLMClient, LLMError, LLMResponse, load_config, resolve_context_limit, resolve_session_model
from session import HOST_INTERNAL_METADATA_KEY, Session, _is_internal_work_card_message
from tools.schema import ToolErrorCode, tool_fail, to_json

_INTERRUPTED_TOOL_MESSAGE = to_json(
    tool_fail(
        "unknown",
        ToolErrorCode.VALIDATION_ERROR,
        "tool call did not complete (session recovered)",
    )
)

DEFAULT_COMPACT_RATIO = 0.85
# Absolute auto-compact budget (estimated tokens). On 1M-context models the
# ratio alone is ~850k, which real sessions never reach; 0 disables the budget.
DEFAULT_COMPACT_MAX_TOKENS = 150_000
DEFAULT_KEEP_TURNS = 8
DEFAULT_DIGEST_MAX_CHARS = 8000
DEFAULT_SUMMARIZE_TIMEOUT_SEC = 180.0
DEFAULT_PAYLOAD_TRIM_RATIO = 0.70
DEFAULT_TOOL_PAYLOAD_MAX_CHARS = 4000
# Tool bodies older than the recent window are shortened in the LLM payload.
# The cut-off moves once per this many turns so the prefix stays cacheable;
# 0 disables aged trimming.
DEFAULT_TOOL_TRIM_STEP_TURNS = 8
# Bounds for the measured real/estimated token ratio. Never below 1: a low
# reading must not postpone compaction past the model's real ceiling.
TOKEN_ESTIMATE_SCALE_MIN = 1.0
TOKEN_ESTIMATE_SCALE_MAX = 4.0
_TOOL_PAYLOAD_TRUNC_SUFFIX = "\n…[tool output middle truncated for context payload]…\n"
_TOOL_ERROR_LINE_RE = re.compile(r"(?:error|exception|traceback|failed|failure|denied|timeout|fatal|错误|异常|失败|拒绝|超时|错误码)", re.IGNORECASE)
_PATH_HINT_RE = re.compile(
    r"(?:workspace/[\w./-]+|(?:docs|desktop|agent-core)/[\w./-]+|\b[\w.-]+\."
    r"(?:md|py|ts|tsx|json|toml|css|html|bat))\b",
    re.IGNORECASE,
)
_SKIP_DIGEST_USER_PREFIXES = ("[本次会议上下文]", "[内核", "[附件]", "[Harness]")
_ATTACHMENT_LINE_RE = re.compile(r"^- .+? → (.+?) \((.+)\)$")
FIRST_COMPACT_USER_MESSAGE = (
    "较早对话已写入 digest.md；最近 {keep_turns} 轮仍完整保留。可说「压缩」手动触发。"
)
DIGEST_TEMPLATE_SECTIONS = (
    "## 目标",
    "## 已做",
    "## 未决",
    "## 活跃项目",
    "## 关键路径与命令",
    "## 用户约束",
)

_DIGEST_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_LEGACY_DIGEST_HEADINGS = ("## 目标",)


def _valid_digest_body(body: str, *, allow_legacy: bool = True) -> bool:
    """Reject empty, structurally incomplete, or visibly clipped summaries.

    Historical callers/tests produced a single-section ``## 目标`` digest;
    continue accepting that exact legacy shape while requiring all current
    sections whenever a summary uses the expanded template.
    """
    text = body.strip()
    if not text or "\ufffd" in text or DIGEST_SECTION_HEADER.search(text):
        return False
    headings = [match.group(0).strip() for match in _DIGEST_HEADING_RE.finditer(text)]
    if not headings:
        # Older integrations supplied short unstructured one-line summaries.
        # Preserve that non-empty legacy form; once headings are present we
        # enforce the current section structure (or the historical goal-only form).
        return allow_legacy and "\n" not in text and not text.endswith(("…", "...", "[truncated]"))
    if headings[0] != "## 目标":
        return False
    if allow_legacy and headings == list(_LEGACY_DIGEST_HEADINGS):
        return bool(text[len(headings[0]):].strip()) and not text.endswith(("…", "...", "[truncated]"))
    if any(section not in headings for section in DIGEST_TEMPLATE_SECTIONS):
        return False
    if headings != list(DIGEST_TEMPLATE_SECTIONS) or not all(part.strip() for part in _DIGEST_HEADING_RE.split(text)[2::2]):
        return False
    if text.rstrip().endswith(("…", "...", "截断", "[truncated]")):
        return False
    return True


class SummarizeClient(Protocol):
    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        timeout_sec: float | None = None,
    ) -> LLMResponse: ...


@dataclass(frozen=True, slots=True)
class ContextConfig:
    compact_ratio: float
    keep_turns: int
    digest_max_chars: int
    compact_max_tokens: int = DEFAULT_COMPACT_MAX_TOKENS
    tool_trim_step_turns: int = DEFAULT_TOOL_TRIM_STEP_TURNS


@dataclass(frozen=True, slots=True)
class CompactResult:
    compacted: bool
    message: str
    digest_section: int | None = None
    digested_message_count: int = 0


def load_context_config() -> ContextConfig:
    """Load §8.1 constants (env overrides with documented defaults)."""
    ratio_raw = os.environ.get("CONTEXT_COMPACT_RATIO", str(DEFAULT_COMPACT_RATIO))
    keep_raw = os.environ.get("CONTEXT_KEEP_TURNS", str(DEFAULT_KEEP_TURNS))
    digest_raw = os.environ.get("CONTEXT_DIGEST_MAX_CHARS", str(DEFAULT_DIGEST_MAX_CHARS))
    max_tokens_raw = os.environ.get("CONTEXT_COMPACT_MAX_TOKENS", str(DEFAULT_COMPACT_MAX_TOKENS))
    trim_step_raw = os.environ.get("CONTEXT_TOOL_TRIM_STEP_TURNS", str(DEFAULT_TOOL_TRIM_STEP_TURNS))
    return ContextConfig(
        compact_ratio=float(ratio_raw),
        keep_turns=int(keep_raw),
        digest_max_chars=int(digest_raw),
        compact_max_tokens=int(max_tokens_raw),
        tool_trim_step_turns=int(trim_step_raw),
    )


def summarize_timeout_sec() -> float:
    raw = os.environ.get("CONTEXT_SUMMARIZE_TIMEOUT_SEC", str(int(DEFAULT_SUMMARIZE_TIMEOUT_SEC)))
    try:
        value = float(raw)
    except ValueError:
        value = DEFAULT_SUMMARIZE_TIMEOUT_SEC
    return max(1.0, value)


def payload_trim_threshold_tokens(model: str, *, config: ContextConfig | None = None) -> int:
    cfg = config or load_context_config()
    limit = resolve_context_limit(model)
    raw = os.environ.get("CONTEXT_PAYLOAD_TRIM_RATIO", str(DEFAULT_PAYLOAD_TRIM_RATIO))
    try:
        ratio = float(raw)
    except ValueError:
        ratio = DEFAULT_PAYLOAD_TRIM_RATIO
    return int(limit * ratio)


def trim_tool_payloads_for_llm(
    messages: list[dict[str, Any]],
    *,
    max_chars: int = DEFAULT_TOOL_PAYLOAD_MAX_CHARS,
) -> tuple[list[dict[str, Any]], int]:
    """Shorten oversized tool bodies for LLM payload only (disk log unchanged)."""
    trimmed_count = 0
    out: list[dict[str, Any]] = []
    cap = max(1, max_chars)
    for message in messages:
        if message.get("role") != "tool":
            out.append(message)
            continue
        content = message.get("content")
        if not isinstance(content, str) or len(content) <= max_chars:
            out.append(message)
            continue
        trimmed_count += 1
        out.append({**message, "content": _truncate_tool_output_semantically(content, cap)})
    return out, trimmed_count



def _tail_text(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    fragment = text[-limit:]
    newline = fragment.find("\n")
    return fragment[newline + 1:] if newline >= 0 and newline < limit // 3 else fragment


def _truncate_tool_output_semantically(text: str, max_chars: int) -> str:
    """Retain opening context, high-signal error lines and the final outcome."""
    if len(text) <= max_chars:
        return text
    marker = _TOOL_PAYLOAD_TRUNC_SUFFIX
    if max_chars <= len(marker):
        return text[:max(0, max_chars)]
    budget = max_chars - len(marker)
    lines = text.splitlines(keepends=True)
    error_lines = [line for line in lines if _TOOL_ERROR_LINE_RE.search(line)]
    preferred_error_budget = max(budget // 4, min(96, len(error_lines[-1]) if error_lines else 0))
    error_budget = min(max(0, preferred_error_budget), sum(map(len, error_lines)))
    error_parts: list[str] = []
    used_error = 0
    # Keep the last diagnostic lines first; terminal errors are usually the most useful.
    for line in reversed(error_lines):
        available = error_budget - used_error
        if available <= 0:
            break
        if len(line) <= available:
            error_parts.append(line)
            used_error += len(line)
            continue
        if not error_parts and available >= 12:
            left = max(4, available // 2 - 1)
            right = max(4, available - left - 1)
            error_parts.append(line[:left] + "…" + line[-right:])
            used_error = available
        break
    error_text = "".join(reversed(error_parts))
    remaining = budget - used_error
    head_budget = remaining * 2 // 3
    tail_budget = remaining - head_budget
    head = text[:head_budget]
    tail = _tail_text(text, tail_budget)
    pieces = [head]
    if error_text and error_text not in head and error_text not in tail:
        pieces.append(error_text)
    pieces.append(tail)
    body = pieces[0] + marker + "".join(pieces[1:])
    if len(body) > max_chars:
        body = body[: max(0, max_chars - len(marker))] + marker
    return body

def trim_aged_tool_payloads(
    messages: list[dict[str, Any]],
    *,
    keep_turns: int,
    step_turns: int,
    max_chars: int = DEFAULT_TOOL_PAYLOAD_MAX_CHARS,
) -> tuple[list[dict[str, Any]], int]:
    """Shorten oversized tool bodies in turns older than the recent window.

    The newest ``keep_turns`` turns are never touched. The cut-off only advances
    in multiples of ``step_turns``, so between steps the payload prefix is
    byte-identical and stays in the provider's prompt cache.
    """
    if step_turns <= 0:
        return messages, 0
    turn_ranges = iter_turn_ranges(messages, 0)
    aged_turns = len(turn_ranges) - max(0, keep_turns)
    cutoff_turn = (aged_turns // step_turns) * step_turns if aged_turns > 0 else 0
    if cutoff_turn <= 0:
        return messages, 0
    cutoff_index = turn_ranges[cutoff_turn][0]
    trimmed_head, count = trim_tool_payloads_for_llm(messages[:cutoff_index], max_chars=max_chars)
    if count == 0:
        return messages, 0
    return [*trimmed_head, *messages[cutoff_index:]], count


def build_llm_messages_with_optional_trim(
    session: Session,
    system_prompt: str,
    model: str,
    *,
    force_trim: bool = False,
    include_images: bool = False,
    config: ContextConfig | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Build payload; trim tool bodies when still above post-compact threshold."""
    messages = build_llm_messages(session, include_images=include_images)
    tokens = estimate_context_tokens(system_prompt, messages)
    threshold = payload_trim_threshold_tokens(model, config=config)
    if not force_trim and tokens < threshold:
        return messages, False
    trimmed, count = trim_tool_payloads_for_llm(messages)
    if count == 0:
        return messages, False
    return trimmed, True


def estimate_text_tokens(text: str) -> int:
    """MVP token heuristic (RUNTIME.md §8.1): len(text) // 4."""
    return len(text) // 4


def estimate_message_tokens(message: dict[str, Any]) -> int:
    total = 0
    content = message.get("content")
    if isinstance(content, str):
        total += estimate_text_tokens(content)
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for call in tool_calls:
            if isinstance(call, dict):
                fn = call.get("function")
                if isinstance(fn, dict):
                    for key in ("name", "arguments"):
                        value = fn.get(key)
                        if isinstance(value, str):
                            total += estimate_text_tokens(value)
    return total


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    return sum(estimate_message_tokens(message) for message in messages)


def estimate_context_tokens(system_prompt: str, messages: list[dict[str, Any]]) -> int:
    return estimate_text_tokens(system_prompt) + estimate_messages_tokens(messages)


def record_prompt_token_usage(
    session: Session,
    system_prompt: str,
    llm_messages: list[dict[str, Any]],
    usage: dict[str, Any] | None,
) -> None:
    """Calibrate the len // 4 heuristic against the provider's real prompt_tokens.

    The heuristic under-counts CJK text (about one token per character) and
    ignores tool schemas. The scale is re-measured on every main-loop call, so
    budget checks track what the provider actually billed for the last payload.
    """
    prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    if not isinstance(prompt_tokens, (int, float)) or prompt_tokens <= 0:
        return
    if any(not isinstance(message.get("content"), (str, type(None))) for message in llm_messages):
        return  # image parts are billed but not estimated; the ratio would be meaningless
    estimated = estimate_context_tokens(system_prompt, llm_messages)
    if estimated <= 0:
        return
    session.token_estimate_scale = min(
        TOKEN_ESTIMATE_SCALE_MAX,
        max(TOKEN_ESTIMATE_SCALE_MIN, prompt_tokens / estimated),
    )


def _calibrated_tokens(session: Session, estimated: int) -> int:
    return int(estimated * session.token_estimate_scale)


def effective_compact_start(session: Session) -> int:
    """First message index eligible for digest (anchor at 0 is never digested)."""
    start = session.meta.compact_before_index
    if has_anchor_message(session) and start < 1:
        return 1
    return start


def iter_turn_ranges(messages: list[dict[str, Any]], start: int) -> list[tuple[int, int]]:
    """Half-open [start, end) ranges; one turn ≈ user + following assistant/tool chain."""
    if start >= len(messages):
        return []

    ranges: list[tuple[int, int]] = []
    index = start
    while index < len(messages):
        if messages[index].get("role") != "user":
            index += 1
            continue
        turn_start = index
        index += 1
        while index < len(messages) and messages[index].get("role") != "user":
            index += 1
        ranges.append((turn_start, index))
    return ranges


def compute_compact_split_index(
    messages: list[dict[str, Any]],
    compact_before: int,
    *,
    keep_turns: int,
) -> int | None:
    """Index where digest ends and kept turns begin; None if nothing to digest."""
    turn_ranges = iter_turn_ranges(messages, compact_before)
    if len(turn_ranges) <= keep_turns:
        return None
    split_index = turn_ranges[-keep_turns][0]
    if split_index <= compact_before:
        return None
    return split_index


def repair_orphaned_tool_calls(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure every assistant ``tool_calls`` block has matching tool role replies.

    OpenAI-compatible APIs reject histories where tool_call_ids lack tool messages
    (e.g. sidecar crash or confirm interrupt after the assistant line was persisted).
    """
    if not messages:
        return []

    repaired: list[dict[str, Any]] = []
    index = 0
    total = len(messages)

    while index < total:
        message = messages[index]
        tool_calls = message.get("tool_calls")
        if message.get("role") == "assistant" and isinstance(tool_calls, list) and tool_calls:
            repaired.append(message)
            index += 1
            existing: dict[str, dict[str, Any]] = {}
            while index < total and messages[index].get("role") == "tool":
                tool_message = messages[index]
                call_id = tool_message.get("tool_call_id")
                if isinstance(call_id, str) and call_id:
                    existing[call_id] = tool_message
                repaired.append(tool_message)
                index += 1
            for tool_call in tool_calls:
                if not isinstance(tool_call, dict):
                    continue
                call_id = tool_call.get("id")
                if not isinstance(call_id, str) or not call_id:
                    continue
                if call_id not in existing:
                    repaired.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": _INTERRUPTED_TOOL_MESSAGE,
                        }
                    )
            continue

        repaired.append(message)
        index += 1

    return repaired


def _repair_json_arguments(text: str) -> str:
    """Best-effort fix for common model JSON mistakes in tool arguments."""
    if not text:
        return text
    text = re.sub(r",\s*([}\]])", r"\1", text)
    if text.startswith("{") and "'" in text and '"' not in text:
        text = re.sub(r"'([^']*)'", r'"\1"', text)
    return text


def _normalize_tool_call_arguments(raw: Any) -> str:
    """Ensure tool_call.function.arguments is a JSON object encoded as a string."""
    if isinstance(raw, dict):
        return json.dumps(raw, ensure_ascii=False)
    if not isinstance(raw, str):
        raw = "{}" if raw is None else str(raw)
    text = raw.strip() or "{}"
    for candidate in (text, _repair_json_arguments(text)):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return json.dumps(parsed, ensure_ascii=False)
    return "{}"


def repair_malformed_tool_call_arguments(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize assistant tool_call argument strings for strict OpenAI-compatible APIs."""
    if not messages:
        return []

    repaired: list[dict[str, Any]] = []
    for message in messages:
        if message.get("role") != "assistant":
            repaired.append(message)
            continue
        tool_calls = message.get("tool_calls")
        if not isinstance(tool_calls, list) or not tool_calls:
            repaired.append(message)
            continue

        new_tool_calls: list[dict[str, Any]] = []
        changed = False
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                new_tool_calls.append(tool_call)
                continue
            tool_copy = dict(tool_call)
            function = tool_call.get("function")
            if isinstance(function, dict):
                function_copy = dict(function)
                normalized = _normalize_tool_call_arguments(function.get("arguments"))
                if normalized != function.get("arguments"):
                    function_copy["arguments"] = normalized
                    changed = True
                tool_copy["function"] = function_copy
            new_tool_calls.append(tool_copy)

        if changed:
            message_copy = dict(message)
            message_copy["tool_calls"] = new_tool_calls
            repaired.append(message_copy)
        else:
            repaired.append(message)

    return repaired


def repair_stray_tool_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop tool messages that are not a reply to the current assistant tool_calls block.

    DeepSeek/OpenAI reject payloads where a ``tool`` message is not preceded by a
    matching assistant ``tool_calls`` entry (e.g. late tool result after a final
    assistant text line).
    """
    if not messages:
        return []

    repaired: list[dict[str, Any]] = []
    pending_ids: set[str] | None = None

    for message in messages:
        role = message.get("role")
        if role == "assistant":
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                pending_ids = {
                    call_id
                    for tool_call in tool_calls
                    if isinstance(tool_call, dict)
                    for call_id in [tool_call.get("id")]
                    if isinstance(call_id, str) and call_id
                }
            else:
                pending_ids = None
            repaired.append(message)
            continue

        if role == "tool":
            call_id = message.get("tool_call_id")
            if (
                pending_ids
                and isinstance(call_id, str)
                and call_id in pending_ids
            ):
                repaired.append(message)
                pending_ids.discard(call_id)
                if not pending_ids:
                    pending_ids = None
            continue

        pending_ids = None
        repaired.append(message)

    return repaired


def repair_tool_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize tool-call pairing and argument encoding for OpenAI-compatible chat APIs."""
    messages = repair_malformed_tool_call_arguments(messages)
    return repair_stray_tool_messages(repair_orphaned_tool_calls(messages))


def _image_data_uri_for_attachment(
    session: Session,
    ref: str,
    mime: str,
) -> str | None:
    from file_stage import MAX_IMAGE_INPUT_BYTES, is_image_mime

    if not is_image_mime(mime):
        return None
    try:
        path = session.paths.resolve_under_agent(ref, must_exist=True)
        raw = path.read_bytes()
    except (OSError, ValueError, FileNotFoundError):
        return None
    if len(raw) > MAX_IMAGE_INPUT_BYTES:
        return None
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _vision_data_uris_for_attachment(
    session: Session,
    ref: str,
    mime: str,
) -> list[str]:
    from file_stage import is_image_mime
    from pdf_vision import is_pdf_mime, render_pdf_page_data_uris

    if is_image_mime(mime):
        single = _image_data_uri_for_attachment(session, ref, mime)
        return [single] if single else []
    if not is_pdf_mime(mime):
        return []
    try:
        path = session.paths.resolve_under_agent(ref, must_exist=True)
    except (OSError, ValueError, FileNotFoundError):
        return []
    try:
        return render_pdf_page_data_uris(path)
    except RuntimeError:
        return []


def _multimodal_user_content(session: Session, content: str, *, images=None) -> list[dict[str, Any]] | None:
    if not content.strip().startswith("[附件]"):
        return None
    blocks: list[dict[str, Any]] = [{"type": "text", "text": content}]
    vision_count = 0
    for line in content.splitlines()[1:]:
        match = _ATTACHMENT_LINE_RE.match(line.strip())
        if not match:
            continue
        ref, metadata = match.groups()
        mime = re.split(r"[;,；]", metadata.rsplit(",", maxsplit=1)[-1], maxsplit=1)[0].strip()
        for data_uri in _vision_data_uris_for_attachment(session, ref.strip(), mime):
            if images is not None and mime.casefold().startswith("image/"):
                images[ref.strip()] = data_uri
            detail = "high" if mime.casefold() == "application/pdf" else "auto"
            blocks.append(
                {
                    "type": "image_url",
                    "image_url": {"url": data_uri, "detail": detail},
                }
            )
            vision_count += 1
    return blocks if vision_count else None


def has_image_attachment(messages: list[dict[str, Any]]) -> bool:
    """Return whether persisted user messages need a vision-capable model."""
    return has_vision_attachment(messages)


def has_vision_attachment(messages: list[dict[str, Any]]) -> bool:
    """Image or PDF attachments that can be sent as multimodal input."""
    from file_stage import is_image_mime
    from pdf_vision import is_pdf_mime

    for message in messages:
        content = message.get("content")
        if not isinstance(content, str) or not content.strip().startswith("[附件]"):
            continue
        for line in content.splitlines()[1:]:
            match = _ATTACHMENT_LINE_RE.match(line.strip())
            if not match:
                continue
            _, metadata = match.groups()
            mime = re.split(r"[;,；]", metadata.rsplit(",", maxsplit=1)[-1], maxsplit=1)[0].strip()
            if is_image_mime(mime) or is_pdf_mime(mime):
                return True
    return False


def _attach_multimodal_images(
    session: Session,
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        if message.get("role") != "user" or not isinstance(message.get("content"), str):
            out.append(message)
            continue
        content = _multimodal_user_content(session, str(message["content"]))
        out.append({**message, "content": content} if content is not None else message)
    return out


def build_llm_messages(
    session: Session,
    *,
    include_images: bool = False,
    config: ContextConfig | None = None,
) -> list[dict[str, Any]]:
    """Messages for LLM payload: anchor + post-digest history (disk keeps full log).

    Oversized tool bodies outside the recent window are shortened here, so token
    estimates and the payload actually sent always agree.
    """
    messages = session.messages
    if not messages:
        return []

    start = effective_compact_start(session)
    def is_interrupted_stream(message: dict[str, Any]) -> bool:
        metadata = message.get(HOST_INTERNAL_METADATA_KEY)
        return isinstance(metadata, dict) and metadata.get("stream_incomplete") is True

    def is_work_instruction_message(message: dict[str, Any]) -> bool:
        metadata = message.get(HOST_INTERNAL_METADATA_KEY)
        return isinstance(metadata, dict) and metadata.get("work_instruction") is True

    if has_anchor_message(session) and not _is_internal_work_card_message(messages[0]):
        anchor = messages[0]
        tail = [message for message in messages[start:]
                if not _is_internal_work_card_message(message) and not is_interrupted_stream(message)
                and not is_work_instruction_message(message)]
        if start <= 1 and not tail:
            result = repair_tool_messages([anchor])
        elif start <= 1:
            result = repair_tool_messages([anchor, *tail])
        else:
            result = repair_tool_messages([anchor, *tail])
    else:
        result = repair_tool_messages([message for message in messages[start:]
                                       if not _is_internal_work_card_message(message)
                                       and not is_interrupted_stream(message)
                                       and not is_work_instruction_message(message)])
    # Legacy [Harness]/狂奔续接 lines in old transcripts never reach the model.
    result = _drop_harness_chat_messages(result)
    # Only the top-level reserved namespace is host-private. Never mutate the
    # persisted history or strip user content/tool arguments with similar text.
    result = [{key: value for key, value in message.items()
               if key != HOST_INTERNAL_METADATA_KEY} for message in result]
    from assistant_delivery import delivery_content_gate_enabled, sanitize_llm_messages_delivery_content

    if delivery_content_gate_enabled(session):
        result = sanitize_llm_messages_delivery_content(result)
    cfg = config or load_context_config()
    result, _ = trim_aged_tool_payloads(
        result,
        keep_turns=cfg.keep_turns,
        step_turns=cfg.tool_trim_step_turns,
    )
    return _attach_multimodal_images(session, result) if include_images else result


def _drop_harness_chat_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ordinary mode: do not feed [Harness]/狂奔续接 routing lines to the main model."""
    from exec_reliability import is_internal_harness_chat_line

    kept: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        content = message.get("content")
        if role in {"user", "assistant"} and isinstance(content, str):
            if is_internal_harness_chat_line(content):
                continue
        kept.append(message)
    return kept


def _main_context_model(session: Session) -> str:
    from llm_routing import resolve_model_id_for_role
    return resolve_model_id_for_role("main_turn", session.meta, paths=session.paths)


def _compact_pressure(
    system_prompt: str,
    session: Session,
    *,
    model: str | None,
    config: ContextConfig,
) -> tuple[int, int]:
    """(estimated payload tokens, hard threshold = LLM_CONTEXT_LIMIT × CONTEXT_COMPACT_RATIO)."""
    resolved_model = model or _main_context_model(session)
    limit = resolve_context_limit(resolved_model, paths=session.paths)
    llm_messages = build_llm_messages(session, config=config)
    tokens = _calibrated_tokens(session, estimate_context_tokens(system_prompt, llm_messages))
    return tokens, int(limit * config.compact_ratio)


def is_over_hard_compact_limit(
    system_prompt: str,
    session: Session,
    *,
    model: str | None = None,
    config: ContextConfig | None = None,
) -> bool:
    """True when the payload is near the model's real ceiling, not just the soft budget."""
    cfg = config or load_context_config()
    tokens, hard_threshold = _compact_pressure(system_prompt, session, model=model, config=cfg)
    return tokens >= hard_threshold


def should_auto_compact(
    system_prompt: str,
    session: Session,
    *,
    model: str | None = None,
    config: ContextConfig | None = None,
) -> bool:
    """True when the estimated payload should be compacted before the next call.

    Hard limit: LLM_CONTEXT_LIMIT × CONTEXT_COMPACT_RATIO, always compacts.
    Soft budget: CONTEXT_COMPACT_MAX_TOKENS, compacts only once at least half a
    window of turns is digestible, so a tool-heavy recent window does not cause
    one summarize call (and one digest section) per new turn.
    """
    cfg = config or load_context_config()
    tokens, hard_threshold = _compact_pressure(system_prompt, session, model=model, config=cfg)
    if tokens >= hard_threshold:
        return True
    if cfg.compact_max_tokens <= 0 or tokens < cfg.compact_max_tokens:
        return False
    turn_ranges = iter_turn_ranges(session.messages, effective_compact_start(session))
    digestible_turns = len(turn_ranges) - cfg.keep_turns
    return digestible_turns >= max(1, cfg.keep_turns // 2)


def estimate_session_context_tokens(session: Session, *, system_prompt: str | None = None) -> int:
    """Estimate tokens for the payload that would be sent on the next main-agent call."""
    system = system_prompt
    if system is None:
        try:
            from loader import build_system_prompt

            system = build_system_prompt(session).prompt
        except Exception:
            system = ""
    return _calibrated_tokens(session, estimate_context_tokens(system, build_llm_messages(session)))


def validate_llm_model_switch(session: Session, raw_model: str) -> str:
    """Normalize target model and refuse unsafe Pro→Flash downgrades.

    Policy (B): if estimated context ≥ target_limit × CONTEXT_COMPACT_RATIO (default 85%),
    refuse — user must 「压缩」 or 「新会话」 first. No silent auto-compact on switch.
    """
    from llm_client import normalize_session_model
    from session import SessionError

    canonical = normalize_session_model(raw_model)
    if canonical is None:
        raise SessionError(
            f"unsupported llm model: {raw_model!r} (pick a model from session.models)"
        )

    target_limit = resolve_context_limit(canonical)
    current_model = session.meta.llm_model or resolve_session_model(list(session.meta.topics))
    current_limit = resolve_context_limit(current_model)

    # Same ceiling or upgrade (flash→pro): always OK.
    if target_limit >= current_limit:
        return canonical

    cfg = load_context_config()
    threshold = int(target_limit * cfg.compact_ratio)
    tokens = estimate_session_context_tokens(session)
    if tokens >= threshold:
        raise SessionError(
            f"当前上下文约 {tokens} tokens，已达 Flash 切换阈值"
            f"（{threshold}/{target_limit}，{int(cfg.compact_ratio * 100)}%）。"
            "请先「压缩」或「新会话」后再切到 Flash。"
        )
    return canonical


def count_digest_sections(digest_path: Path) -> int:
    if not digest_path.is_file():
        return 0
    text = digest_path.read_text(encoding="utf-8")
    numbers = [int(match) for match in DIGEST_SECTION_HEADER.findall(text)]
    return max(numbers) if numbers else 0


@dataclass(frozen=True, slots=True)
class DigestFormatOptions:
    include_tools: bool = True
    max_content_chars: int | None = None
    max_total_chars: int | None = None


def _clip_text(text: str, max_chars: int | None) -> str:
    if max_chars is None or len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return "…"
    return text[: max_chars - 1] + "…"


def format_messages_for_digest(
    messages: list[dict[str, Any]],
    *,
    options: DigestFormatOptions | None = None,
) -> str:
    opts = options or DigestFormatOptions()
    lines: list[str] = []
    total = 0
    for message in messages:
        if _is_internal_work_card_message(message):
            continue
        role = message.get("role", "?")
        if role == "tool" and not opts.include_tools:
            continue
        content = message.get("content")
        block = ""
        if isinstance(content, str) and content.strip():
            body = _clip_text(content.strip(), opts.max_content_chars)
            block = f"[{role}]\n{body}"
        elif role == "assistant" and message.get("tool_calls"):
            tool_lines = [f"[{role}] (tool_calls)"]
            for call in message.get("tool_calls", []):
                if not isinstance(call, dict):
                    continue
                fn = call.get("function")
                if isinstance(fn, dict):
                    name = fn.get("name", "?")
                    tool_lines.append(f"  - {name}")
            block = "\n".join(tool_lines)
        elif role == "tool":
            preview = content if isinstance(content, str) else str(content)
            preview = _clip_text(preview, opts.max_content_chars or 500)
            block = f"[{role}]\n{preview}"
        if not block:
            continue
        sep = "\n\n" if lines else ""
        projected = total + len(sep) + len(block)
        if opts.max_total_chars is not None and projected > opts.max_total_chars:
            remaining = opts.max_total_chars - total - len(sep)
            if remaining > 20:
                block = _clip_text(block, remaining)
                lines.append(block)
            break
        if sep:
            lines.append(block)
            total = projected
        else:
            lines.append(block)
            total = len(block)
    return "\n\n".join(lines)


def _is_summarize_policy_rejection(exc: Exception) -> bool:
    text = str(exc).casefold()
    return "content policy" in text or "content_policy" in text


def _summarize_model_candidates(session: Session, primary: str) -> list[str]:
    models: list[str] = []
    for candidate in (primary,):
        if candidate and candidate not in models:
            models.append(candidate)
    try:
        from llm_models import get_registry

        flash_id = get_registry(session.paths).default_flash_id
        if flash_id and flash_id not in models:
            models.append(flash_id)
    except Exception:
        pass
    return models


def _mechanical_digest_body(session: Session, messages: list[dict[str, Any]]) -> str:
    goal_text = session.goal.strip() or "(unset)"
    user_snippets: list[str] = []
    assistant_snippets: list[str] = []
    tool_names: list[str] = []
    path_hints: set[str] = set()

    for message in messages:
        if _is_internal_work_card_message(message):
            continue
        role = message.get("role")
        content = message.get("content")
        if role == "user" and isinstance(content, str):
            text = content.strip()
            if not text or any(text.startswith(prefix) for prefix in _SKIP_DIGEST_USER_PREFIXES):
                continue
            user_snippets.append(_clip_text(text.replace("\n", " "), 240))
            for match in _PATH_HINT_RE.findall(text):
                path_hints.add(match)
        elif role == "assistant" and isinstance(content, str):
            text = content.strip()
            if text:
                assistant_snippets.append(_clip_text(text.replace("\n", " "), 180))
                for match in _PATH_HINT_RE.findall(text):
                    path_hints.add(match)
        elif role == "assistant" and message.get("tool_calls"):
            for call in message.get("tool_calls", []):
                if not isinstance(call, dict):
                    continue
                fn = call.get("function")
                if isinstance(fn, dict):
                    name = str(fn.get("name", "")).strip()
                    if name:
                        tool_names.append(name)
        elif role == "tool" and isinstance(content, str):
            for match in _PATH_HINT_RE.findall(content):
                path_hints.add(match)

    recent_users = user_snippets[-6:]
    recent_assistant = assistant_snippets[-4:]
    project_hint = _project_digest_hint(session)
    paths_block = "\n".join(f"- {item}" for item in sorted(path_hints)[:24]) or "(无)"
    tools_block = "\n".join(f"- {name}" for name in tool_names[-12:]) or "(无)"
    users_block = "\n".join(f"- {line}" for line in recent_users) or "(无)"
    assistant_block = "\n".join(f"- {line}" for line in recent_assistant) or "(无)"
    return (
        "## 目标\n"
        f"{goal_text}\n\n"
        "## 已做\n"
        f"{assistant_block}\n\n"
        "## 未决\n"
        f"{users_block}\n\n"
        "## 活跃项目\n"
        f"{project_hint or '(无)'}\n\n"
        "## 关键路径与命令\n"
        f"{paths_block}\n"
        f"工具调用：\n{tools_block}\n\n"
        "## 用户约束\n"
        "(机械摘要：摘要模型因内容策略拒绝，仅保留路径/任务线索)"
    )


def build_digest_summarize_prompt(
    *,
    goal: str,
    transcript: str,
    project_hint: str = "",
    prior_digest: str = "",
    max_chars: int | None = None,
) -> str:
    """Summarize prompt; with ``prior_digest`` the model returns one merged summary."""
    sections = "\n".join(DIGEST_TEMPLATE_SECTIONS)
    project_line = f"\n活跃项目提示：{project_hint}\n" if project_hint.strip() else ""
    prior = prior_digest.strip()
    if prior:
        intro = (
            "下面有「已有摘要」（更早对话的摘要）和其后的新「对话片段」。"
            "请把两者合并为一份更新后的结构化摘要，它将取代已有摘要，用于后续续聊时回忆上下文。\n"
        )
        merge_rules = (
            "- 已有摘要中仍然有效的用户约束、关键路径与命令、未决事项必须保留，不得因为新片段没提到而丢弃\n"
            "- 已被新片段解决或推翻的内容，按最新状态改写；「已做」中的旧细节可合并精简\n"
        )
        prior_block = f"已有摘要：\n{prior}\n\n"
    else:
        intro = "将以下对话片段压缩为结构化摘要，用于后续续聊时回忆上下文。\n"
        merge_rules = ""
        prior_block = ""
    length_rule = f"- 全文不超过 {max_chars} 字符\n" if max_chars else ""
    return (
        f"{intro}"
        "要求：\n"
        f"- 严格使用以下 Markdown 二级标题（缺一不可）：\n{sections}\n"
        "- 「活跃项目」须写明 project_root 与未完成的工作（以 git diff、会话和最近一次验证为准，勿猜）\n"
        "- 只输出摘要正文，不要前言或结语；各节不可留空，无内容写（无）。明确区分提议、已确认、已否决和已撤销的决定。\n"
        "- 保留具体路径、命令、文件名与用户明确约束\n"
        "- 若有关键事实需长期保留，在「用户约束」末尾注明：可说「记住」写入 evolve\n"
        f"{merge_rules}"
        f"{length_rule}"
        f"\n本次会议目标：{goal.strip() or '(unset)'}{project_line}\n\n"
        f"{prior_block}"
        f"对话片段：\n{transcript}"
    )


def _project_digest_hint(session: Session) -> str:
    if session.meta.active_shell != "project" or not session.meta.project_root:
        return ""
    return (
        f"根 {session.meta.project_root}；未完成工作以 git diff 与最近验证为准"
    )


def summarize_messages_for_digest(
    session: Session,
    messages: list[dict[str, Any]],
    llm: SummarizeClient,
    *,
    config: ContextConfig | None = None,
    timeout_sec: float | None = None,
    prior_digest: str = "",
) -> tuple[str, bool]:
    """Return (digest body, used_mechanical_fallback).

    With ``prior_digest`` a non-mechanical body is cumulative: it folds the prior
    summary in and can replace it. The mechanical fallback only covers ``messages``.
    """
    cfg = config or load_context_config()
    # Empty output is never a valid replacement section, even when an older
    # digest exists; callers must keep the index unchanged on this sentinel.
    primary_model = session.meta.llm_model or resolve_session_model(session.meta.topics)
    effective_timeout = summarize_timeout_sec() if timeout_sec is None else timeout_sec
    strategies: list[DigestFormatOptions] = [
        DigestFormatOptions(),
        DigestFormatOptions(include_tools=False, max_content_chars=1200, max_total_chars=120_000),
        DigestFormatOptions(include_tools=False, max_content_chars=400, max_total_chars=40_000),
    ]
    policy_rejected = False

    from context_evolution import apply_policy
    summary_input, _ = trim_tool_payloads_for_llm(apply_policy(session, messages))
    for options in strategies:
        transcript = format_messages_for_digest(summary_input, options=options)
        if not transcript.strip():
            return "", False
        prompt = build_digest_summarize_prompt(
            goal=session.goal,
            transcript=transcript,
            project_hint=_project_digest_hint(session),
            prior_digest=prior_digest,
            max_chars=cfg.digest_max_chars,
        )
        for model in _summarize_model_candidates(session, primary_model):
            try:
                response = llm.chat(
                    [{"role": "user", "content": prompt}],
                    model=model,
                    tools=None,
                    temperature=0.0,
                    timeout_sec=effective_timeout,
                )
            except LLMError as exc:
                if _is_summarize_policy_rejection(exc):
                    policy_rejected = True
                    continue
                raise
            body = (response.content or "").strip()
            finish_reason = getattr(response, "finish_reason", None)
            if not body or str(finish_reason or "").strip().lower() in {"length", "max_tokens", "token_limit"}:
                return "", False
            if not _valid_digest_body(body, allow_legacy=not isinstance(llm, LLMClient)):
                return "", False
            if len(body) > cfg.digest_max_chars:
                return "", False
            return body, False

    if policy_rejected:
        body = _mechanical_digest_body(session, messages)
        return _truncate_digest(body, cfg.digest_max_chars), True

    return "", False


def load_active_digest(session: Session) -> str:
    """Live part of digest.md: the newest cumulative section and anything after it."""
    if not session.digest_path.is_file():
        return ""
    return active_digest_text(session.digest_path.read_text(encoding="utf-8"))


def append_digest_section(session: Session, body: str, *, cumulative: bool = False) -> int:
    """Append a section; digest.md stays append-only so every past summary is kept.

    ``cumulative`` marks a section that already folds in all earlier ones, which
    makes it the only one injected into the prompt.
    """
    section_number = count_digest_sections(session.digest_path) + 1
    header = digest_section_header(section_number, cumulative=cumulative)
    block = f"{header}\n\n{body.strip()}\n"
    from file_guard import atomic_write_text
    if session.digest_path.is_file():
        existing = session.digest_path.read_text(encoding="utf-8").rstrip()
        block = f"{existing}\n\n{block}"
    else:
        session.session_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(session.digest_path, block, agent_root=session.paths.agent_root)
    return section_number


def compact_context(
    session: Session,
    llm: SummarizeClient,
    *,
    force: bool = False,
    system_prompt: str | None = None,
    config: ContextConfig | None = None,
    on_summarize_begin: Callable[[], None] | None = None,
    on_summarize_end: Callable[[], None] | None = None,
) -> CompactResult:
    """Compress earlier turns into digest.md; messages.jsonl on disk stays完整."""
    session.ensure_messages_loaded()
    cfg = config or load_context_config()
    compact_before = effective_compact_start(session)
    split_index = compute_compact_split_index(
        session.messages,
        compact_before,
        keep_turns=cfg.keep_turns,
    )
    if split_index is None:
        return CompactResult(
            compacted=False,
            message="无需压缩：可摘要轮次不足（需超过保留的最近轮数）。",
        )

    if not force:
        from loader import build_system_prompt

        system = system_prompt if system_prompt is not None else build_system_prompt(session).prompt
        if not should_auto_compact(system, session, config=cfg):
            return CompactResult(compacted=False, message="未达自动压缩阈值。")

    to_digest = session.messages[compact_before:split_index]
    if not to_digest:
        return CompactResult(
            compacted=False,
            message="无需压缩：没有可摘要的历史消息。",
        )

    if on_summarize_begin is not None:
        on_summarize_begin()
    try:
        digest_body, mechanical = summarize_messages_for_digest(
            session,
            to_digest,
            llm,
            config=cfg,
            prior_digest=load_active_digest(session),
        )
    finally:
        if on_summarize_end is not None:
            on_summarize_end()
    return _commit_compaction(session, cfg, split_index, to_digest, digest_body, mechanical)


def _commit_compaction(session, cfg, split_index, to_digest, digest_body, mechanical) -> CompactResult:
    if not _valid_digest_body(digest_body):
        return CompactResult(compacted=False, message="摘要为空、结构不完整或被截断，未写入 digest，索引未推进。")
    from context_ledger import warm_index, evidence_indices, coverage_warning
    from file_guard import atomic_write_text
    previous = session.digest_path.read_text(encoding="utf-8") if session.digest_path.is_file() else None
    old_index = session.meta.compact_before_index
    old_refs = session.meta.context_evidence
    refs = evidence_indices(session, split_index)
    missed = coverage_warning(session, refs, digest_body)
    section_number = append_digest_section(session, digest_body, cumulative=not mechanical)
    session.meta.context_evidence = refs
    session.meta.compact_before_index = split_index
    try:
        session.save()
    except Exception:
        session.meta.compact_before_index = old_index
        session.meta.context_evidence = old_refs
        if previous is None:
            session.digest_path.unlink(missing_ok=True)
        else:
            atomic_write_text(session.digest_path, previous, agent_root=session.paths.agent_root, allow_truncate_to_empty=True)
        raise
    try:
        from context_evolution import evaluate
        report = evaluate(session, to_digest, digest_body, mechanical=mechanical)
        session._compact_experiment = ('已采用重点摘录' if report.get('selected_policy') == 'evidence'
                                       else '保留默认策略') if report.get('ok') else '评估未保存'
    except Exception:
        session._compact_experiment = '评估失败，摘要已保存'
    warm_index(session)
    session._compact_status = ("机械摘要" if mechanical else "摘要已保存") + f" · {len(to_digest)} 条消息"


    base_message = (
        f"已压缩：摘要 {len(to_digest)} 条消息 → digest.md §压缩 {section_number}；"
        f"保留最近 {cfg.keep_turns} 轮完整对话。"
    )
    if mechanical:
        base_message = (
            f"已压缩（机械摘要）：摘要模型因内容策略拒绝 LLM 请求，已写入路径/任务线索。"
            f" {len(to_digest)} 条 → digest.md §压缩 {section_number}；"
            f"保留最近 {cfg.keep_turns} 轮。"
        )
    if missed:
        session._compact_status += f" · {missed} 条重点消息匹配较低，已保留原文索引"
        base_message += f" {missed} 条重点消息与摘要字面匹配较低，原文可回查。"
    try:
        from day_journal.day_journal_compact import refresh_day_journal_after_compact, touch_day_projects_after_compact

        touch_day_projects_after_compact(session, session.paths)
        refresh_day_journal_after_compact(
            session,
            session.paths,
            CompactResult(
                compacted=True,
                message=base_message,
                digest_section=section_number,
                digested_message_count=len(to_digest),
            ),
        )
    except Exception:
        pass
    return CompactResult(
        compacted=True,
        message=base_message,
        digest_section=section_number,
        digested_message_count=len(to_digest),
    )


def session_memory_event(session: Session, *, quick: bool = False) -> dict[str, Any]:
    """WebSocket / CLI payload for thread memory visibility (TURN-FEEDBACK §5)."""
    from context_background import status as background_status
    compacted = session.digest_path.is_file() or session.meta.compact_before_index > 1
    sections = count_digest_sections(session.digest_path) if session.digest_path.is_file() else 0
    cfg = load_context_config()

    # UX-019: estimate token usage for frontend indicator
    model = _main_context_model(session)
    token_limit = resolve_context_limit(model, paths=session.paths)
    # Deferred load uses messages.jsonl byte size, which does not shrink after compact
    # (disk keeps full history). Use real payload estimate once digest exists.
    use_disk_heuristic = quick and not session._messages_fully_loaded and not compacted
    if use_disk_heuristic:
        from session import _count_file_newlines

        message_count = session.messages_total_count
        if message_count is None:
            message_count = _count_file_newlines(session.messages_path)
        try:
            size = session.messages_path.stat().st_size
            token_usage = max(1, size // 4)
        except OSError:
            token_usage = 0
    else:
        session.ensure_messages_loaded()
        message_count = len(session.messages)
        token_usage = estimate_session_context_tokens(session)

    payload: dict[str, Any] = {
        "type": "session.memory",
        "compact_count": sections,
        "compact_background": background_status(session),
        "compact_experiment": getattr(session, "_compact_experiment", ""),
        "compact_status": getattr(session, "_compact_status", "已压缩" if compacted else "未压缩"),
        "recall_sources": list(getattr(session, "_recall_sources", [])),
        "message_count": message_count,
        "memory_mode": "compact" if compacted else "full",
        "memory_mode_label": "已压缩" if compacted else "未压缩",
        "token_usage": token_usage,
        "token_limit": token_limit,
    }
    if compacted:
        payload["digest_sections"] = sections
        payload["keep_turns"] = cfg.keep_turns
    return payload


def maybe_auto_compact(
    session: Session,
    system_prompt: str,
    llm: SummarizeClient,
    *,
    config: ContextConfig | None = None,
    model: str | None = None,
    on_summarize_begin: Callable[[], None] | None = None,
    on_summarize_end: Callable[[], None] | None = None,
) -> CompactResult | None:
    """Run compact when §8.1 auto threshold is met; returns result or None."""
    cfg = config or load_context_config()
    if not should_auto_compact(system_prompt, session, model=model, config=cfg):
        return None
    result = compact_context(
        session,
        llm,
        force=True,
        system_prompt=system_prompt,
        config=cfg,
        on_summarize_begin=on_summarize_begin,
        on_summarize_end=on_summarize_end,
    )
    return result


def _truncate_digest(text: str, max_chars: int) -> str:
    stripped = text.strip()
    if max_chars <= 0:
        return ""
    if len(stripped) <= max_chars:
        return stripped
    if max_chars == 1:
        return "…"
    return stripped[: max_chars - 1].rstrip() + "…"


def _empty_digest_body(goal: str) -> str:
    goal_text = goal.strip() or "(unset)"
    return (
        "## 目标\n"
        f"{goal_text}\n\n"
        "## 已做\n"
        "(无)\n\n"
        "## 未决\n"
        "(无)\n\n"
        "## 活跃项目\n"
        "(无)\n\n"
        "## 关键路径与命令\n"
        "(无)\n\n"
        "## 用户约束\n"
        "(无)"
    )


def _demo() -> None:
    from agent import _MockLLM
    from loader import build_system_prompt
    from paths import AgentPaths
    from session import SessionMeta, create_new, utc_now_iso

    cfg = load_context_config()
    assert cfg.compact_ratio == DEFAULT_COMPACT_RATIO
    assert cfg.keep_turns == DEFAULT_KEEP_TURNS
    assert cfg.digest_max_chars == DEFAULT_DIGEST_MAX_CHARS
    print("[PASS] default context config")

    broken = [
        {
            "role": "assistant",
            "content": "calling tool",
            "tool_calls": [{"id": "call_x", "type": "function", "function": {"name": "grep", "arguments": "{}"}}],
        },
        {"role": "user", "content": "next question"},
    ]
    fixed = repair_orphaned_tool_calls(broken)
    assert len(fixed) == 3
    assert fixed[1]["role"] == "tool" and fixed[1]["tool_call_id"] == "call_x"
    assert fixed[2]["role"] == "user"
    print("[PASS] repair_orphaned_tool_calls inserts missing tool replies")

    assert estimate_text_tokens("abcd") == 1
    assert estimate_text_tokens("") == 0
    print("[PASS] estimate_text_tokens len//4")

    paths = AgentPaths.discover()
    for sid in ("_context_demo", "_context_threshold", "_context_sparse"):
        demo_dir = paths.data / "sessions" / sid
        if demo_dir.is_dir():
            shutil.rmtree(demo_dir)

    session = create_new(paths, conversation_id="_context_demo")
    session.set_goal("Context compression demo")
    session.set_topics([], phase="S4")
    session.messages = [
        {"role": "user", "content": "[本次会议上下文]\nanchor block"},
    ]
    session.meta.compact_before_index = 1

    for turn in range(12):
        session.messages.append({"role": "user", "content": f"user turn {turn}"})
        session.messages.append({"role": "assistant", "content": f"assistant reply {turn}"})

    assert len(iter_turn_ranges(session.messages, 1)) == 12
    split = compute_compact_split_index(session.messages, 1, keep_turns=cfg.keep_turns)
    assert split is not None
    kept_turns = iter_turn_ranges(session.messages, split)
    assert len(kept_turns) == cfg.keep_turns
    print("[PASS] turn split keeps last K turns")

    full_count_before = len(session.messages)
    mock = _MockLLM(
        responses=[
            LLMResponse(
                model="mock",
                content=(
                    "## 目标\nDemo\n\n## 已做\nEarlier turns\n\n## 未决\n(none)\n\n"
                    "## 关键路径与命令\n(none)\n\n## 用户约束\n(none)"
                ),
                tool_calls=[],
                finish_reason="stop",
                usage=None,
                raw={},
            )
        ]
    )
    result = compact_context(session, mock, force=True)
    assert result.compacted
    assert result.digest_section == 1
    assert len(session.messages) == full_count_before
    assert session.meta.compact_before_index == split
    assert session.digest_path.is_file()
    digest_text = session.digest_path.read_text(encoding="utf-8")
    assert "# 压缩 1" in digest_text
    assert "## 目标" in digest_text
    print("[PASS] compact_context: digest append, messages.jsonl count unchanged")

    llm_messages = build_llm_messages(session)
    assert llm_messages[0]["content"].startswith("[本次会议上下文]")
    assert len(iter_turn_ranges(llm_messages, 1)) == cfg.keep_turns
    print("[PASS] build_llm_messages excludes digested prefix")

    system = build_system_prompt(session).prompt
    assert "Earlier turns" in system or "Demo" in system
    print("[PASS] loader injects digest after compact")

    reloaded = session.messages_path.read_text(encoding="utf-8").count("\n")
    session.save()
    assert reloaded <= session.messages_path.read_text(encoding="utf-8").count("\n")
    print("[PASS] messages.jsonl retains full history on disk")

    tiny_limit_session = create_new(paths, conversation_id="_context_threshold")
    tiny_limit_session.set_goal("threshold test")
    tiny_limit_session.set_topics([], phase="S4")
    tiny_limit_session.messages = [
        {"role": "user", "content": "[本次会议上下文]\nanchor"},
        {"role": "user", "content": "x" * 400},
        {"role": "assistant", "content": "y" * 400},
    ]
    tiny_limit_session.meta.compact_before_index = 1
    tiny_limit_session.meta.llm_model = resolve_session_model([])
    system_tiny = build_system_prompt(tiny_limit_session).prompt
    prev_limit = os.environ.get("LLM_CONTEXT_LIMIT")
    os.environ["LLM_CONTEXT_LIMIT"] = "200"
    try:
        assert should_auto_compact(system_tiny, tiny_limit_session)
        print("[PASS] should_auto_compact at 85% threshold")
    finally:
        if prev_limit is None:
            os.environ.pop("LLM_CONTEXT_LIMIT", None)
        else:
            os.environ["LLM_CONTEXT_LIMIT"] = prev_limit

    second_mock = _MockLLM(
        responses=[
            LLMResponse(
                model="mock",
                content="## 目标\nT\n\n## 已做\nA\n\n## 未决\nN\n\n## 关键路径与命令\nC\n\n## 用户约束\nU",
                tool_calls=[],
                finish_reason="stop",
                usage=None,
                raw={},
            )
        ]
    )
    assert count_digest_sections(session.digest_path) == 1
    section_two = append_digest_section(session, "## 目标\nsecond section")
    assert section_two == 2
    assert count_digest_sections(session.digest_path) == 2
    section_three = append_digest_section(session, "## 目标\nthird section")
    assert section_three == 3
    assert "# 压缩 3" in session.digest_path.read_text(encoding="utf-8")
    print("[PASS] digest sections numbered sequentially")

    sparse = create_new(paths, conversation_id="_context_sparse")
    sparse.set_goal("sparse")
    sparse.messages = [{"role": "user", "content": "[本次会议上下文]\nonly anchor"}]
    sparse.meta.compact_before_index = 1
    sparse_result = compact_context(sparse, second_mock, force=True)
    assert not sparse_result.compacted
    print("[PASS] force compact with insufficient turns is no-op")

    if load_config().api_key:
        print("[SKIP] live digest LLM (set LLM_API_KEY; optional manual test)")
    else:
        print("[SKIP] live digest: LLM_API_KEY not set")


if __name__ == "__main__":
    _demo()
