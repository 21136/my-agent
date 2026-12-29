"""Assemble system prompt: base layer + session overlay (RUNTIME.md §4, TASKS T-204)."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import tomllib
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_AGENT_CORE = Path(__file__).resolve().parent
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from digest_format import active_digest_text
from paths import AgentPaths
from session import Session, SessionMeta, utc_now_iso
from tools.logging import (
    EVENT_SESSION_START,
    EVENT_TOPICS_CONFIRMED,
    EvolveLog,
    read_events,
)
from tools.registry import BUILTIN_TOOLS, ToolRegistry

SECTION_SEPARATOR = "\n---\n"
CORE_REL = Path("prompts") / "core.txt"
TERMINAL_REL = Path("prompts") / "terminal.txt"
INDEX_LEGACY_REL = Path("_index.toml")
INDEX_CORE_REL = Path("_index.core.toml")
INDEX_USER_REL = Path("_index.user.toml")
INDEX_REL = INDEX_LEGACY_REL  # backward-compat alias for tests referencing INDEX_REL
SAFETY_REL = Path("prompts") / "safety.md"
MEMORIES_DIRNAME = "memories"
PROMPTS_DIRNAME = "prompts"

_ARCHIVED_STATUS = frozenset({"archived"})


class TopicIndexError(Exception):
    """Invalid or conflicting topic index (EXTENSIONS §3.3)."""


class TopicRegisterError(ValueError):
    """Invalid topic registration request (EXTENSIONS §4)."""


TOPIC_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_USER_INDEX_HEADER = (
    "# 用户扩展主题 — 由你策展；git diff 此处即你的扩展变更。\n"
    "# 新增主题：REPL「注册主题 <id>」或手改本文件。\n"
    "# 详见 docs/EXTENSIONS.md\n\n"
)


@dataclass(frozen=True, slots=True)
class RegisterTopicSpec:
    topic_id: str
    name: str
    description: str


@dataclass(frozen=True, slots=True)
class RegisterTopicResult:
    topic_id: str
    index_path: str
    prompt_path: str
    memory_dir: str
    tool_dir: str


@dataclass(frozen=True, slots=True)
class TopicIndexEntry:
    id: str
    name: str
    description: str
    prompt: str
    memory_dirs: tuple[str, ...]
    tool_dirs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MemoryIndexEntry:
    memory_id: str
    topics: tuple[str, ...]
    summary: str
    path: str


_DYNAMIC_SYSTEM_SECTIONS = frozenset(
    {
        "session",
        "terminal_scope",
        "turn_discipline",
        "scaffold_tool",
        "evolve_escalation",
        "subagent_summary",
        "project_mode",
        "digest",
        "skill_catalog",
        "skill_index",
        "skill_context",
        "companion_world",
        "companion_sync",
        "companion_identity",
        "personal_memory",
        "decision_recall",
        "tool_reference",
        "builtin_summary",
        "tool_workshop",
        "evolved_catalog",
        "capability_index",
        "evolution",
        "companion_delivery",
    }
)


def is_dynamic_system_section(name: str) -> bool:
    """True for per-turn / per-loop overlays that should not share a cache block."""
    return name in _DYNAMIC_SYSTEM_SECTIONS


def combine_system_prompt_parts(static: str, dynamic: str) -> str:
    """Join cache-split parts (static first) for providers without explicit markers."""
    static_text = static.strip()
    dynamic_text = dynamic.strip()
    if static_text and dynamic_text:
        return f"{static_text}{SECTION_SEPARATOR}{dynamic_text}"
    return static_text or dynamic_text


@dataclass(frozen=True, slots=True)
class LoadedSystem:
    """Assembled system prompt with traceable section order."""

    prompt: str
    section_names: tuple[str, ...]
    static_prompt: str
    dynamic_prompt: str
    static_section_names: tuple[str, ...]
    dynamic_section_names: tuple[str, ...]


def core_prompt_path(agent_core_dir: Path | None = None) -> Path:
    base = agent_core_dir or _AGENT_CORE
    return base / CORE_REL


def load_core_text(*, agent_core_dir: Path | None = None) -> str:
    path = core_prompt_path(agent_core_dir)
    if not path.is_file():
        return "[core.txt missing — implement T-209]"
    return path.read_text(encoding="utf-8").strip()


def terminal_prompt_path(agent_core_dir: Path | None = None) -> Path:
    base = agent_core_dir or _AGENT_CORE
    return base / TERMINAL_REL


TERMINAL_PLANNER_REL = Path("prompts") / "terminal-planner.txt"


def load_terminal_planner_text(*, agent_core_dir: Path | None = None) -> str:
    base = agent_core_dir or _AGENT_CORE
    path = base / TERMINAL_PLANNER_REL
    if not path.is_file():
        return "[terminal-planner.txt missing — implement T-5730]"
    return path.read_text(encoding="utf-8").strip()


def load_terminal_text(*, agent_core_dir: Path | None = None) -> str:
    path = terminal_prompt_path(agent_core_dir)
    if not path.is_file():
        return "[terminal.txt missing — implement T-5705]"
    return path.read_text(encoding="utf-8").strip()


def load_topic_index(evolve_dir: Path) -> list[TopicIndexEntry]:
    """Load merged topic index: ``_index.core.toml`` + ``_index.user.toml``.

    Falls back to legacy ``_index.toml`` when core is absent (EXTENSIONS §3.3).
    """
    core_path = evolve_dir / INDEX_CORE_REL
    if core_path.is_file():
        core_entries = _load_topic_index_file(core_path)
        user_path = evolve_dir / INDEX_USER_REL
        user_entries = _load_topic_index_file(user_path) if user_path.is_file() else []
        return _merge_topic_index(core_entries, user_entries)

    legacy_path = evolve_dir / INDEX_LEGACY_REL
    if legacy_path.is_file():
        return _load_topic_index_file(legacy_path)
    return []


def _load_topic_index_file(index_path: Path) -> list[TopicIndexEntry]:
    if not index_path.is_file():
        return []
    try:
        payload = tomllib.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []

    topics_raw = payload.get("topic")
    if not isinstance(topics_raw, list):
        return []

    entries: list[TopicIndexEntry] = []
    for item in topics_raw:
        if not isinstance(item, dict):
            continue
        topic_id = item.get("id")
        name = item.get("name")
        description = item.get("description")
        prompt = item.get("prompt")
        if not all(isinstance(value, str) and value.strip() for value in (topic_id, name, description, prompt)):
            continue
        memory_dirs = _as_str_tuple(item.get("memory_dirs"))
        tool_dirs = _as_str_tuple(item.get("tool_dirs"))
        entries.append(
            TopicIndexEntry(
                id=topic_id.strip(),
                name=name.strip(),
                description=description.strip(),
                prompt=prompt.strip(),
                memory_dirs=memory_dirs,
                tool_dirs=tool_dirs,
            )
        )
    return entries


def _merge_topic_index(
    core_entries: list[TopicIndexEntry],
    user_entries: list[TopicIndexEntry],
) -> list[TopicIndexEntry]:
    core_ids = {entry.id for entry in core_entries}
    conflicts = sorted({entry.id for entry in user_entries if entry.id in core_ids})
    if conflicts:
        raise TopicIndexError(
            "user topic id conflicts with core index: " + ", ".join(conflicts)
        )
    return [*core_entries, *user_entries]


def copy_evolve_index_files(src_evolve: Path, dst_evolve: Path) -> None:
    """Copy index files present under *src_evolve* into *dst_evolve* (governance demos)."""
    dst_evolve.mkdir(parents=True, exist_ok=True)
    for rel in (INDEX_CORE_REL, INDEX_USER_REL, INDEX_LEGACY_REL):
        src = src_evolve / rel
        if src.is_file():
            shutil.copy2(src, dst_evolve / rel)


def load_core_topic_ids(evolve_dir: Path) -> frozenset[str]:
    core_path = evolve_dir / INDEX_CORE_REL
    if not core_path.is_file():
        return frozenset()
    return frozenset(entry.id for entry in _load_topic_index_file(core_path))


def load_user_topic_ids(evolve_dir: Path) -> frozenset[str]:
    user_path = evolve_dir / INDEX_USER_REL
    if not user_path.is_file():
        return frozenset()
    return frozenset(entry.id for entry in _load_topic_index_file(user_path))


def validate_register_topic_id(topic_id: str, evolve_dir: Path) -> None:
    """Raise :class:`TopicRegisterError` when *topic_id* cannot be registered."""
    text = topic_id.strip()
    if not text:
        raise TopicRegisterError("topic id is required")
    if not TOPIC_ID_RE.fullmatch(text):
        raise TopicRegisterError(
            "topic id must match [a-z][a-z0-9_]* (lowercase letters, digits, underscore)"
        )
    if not (evolve_dir / INDEX_CORE_REL).is_file():
        raise TopicRegisterError(
            "注册主题 requires evolve/_index.core.toml (run T-801 migration first)"
        )
    if text in load_core_topic_ids(evolve_dir):
        raise TopicRegisterError(f"topic id reserved by core index: {text}")
    if text in load_user_topic_ids(evolve_dir):
        raise TopicRegisterError(f"topic already registered in user index: {text}")


def format_user_topic_toml_block(spec: RegisterTopicSpec) -> str:
    prompt_rel = f"prompts/{spec.topic_id}.md"
    memory_dir = f"memories/{spec.topic_id}"
    tool_dir = f"tools/{spec.topic_id}"
    lines = [
        "[[topic]]",
        f'id = {_toml_string(spec.topic_id)}',
        f"name = {_toml_string(spec.name)}",
        f"description = {_toml_string(spec.description)}",
        f"prompt = {_toml_string(prompt_rel)}",
        f'memory_dirs = [{_toml_string(memory_dir)}]',
        f'tool_dirs = [{_toml_string(tool_dir)}]',
    ]
    return "\n".join(lines)


def build_topic_prompt_scaffold(*, name: str, registered_at: str) -> str:
    return (
        f"# {name}\n\n"
        f"> 用户扩展主题 · 注册于 {registered_at}\n"
        "> 在此写下本主题的硬规则（路径、确认策略、常用模式）。\n\n"
        "## 范围\n\n"
        "（待填写）\n\n"
        "## 硬规则\n\n"
        "（待填写）\n"
    )


def format_register_topic_preview(spec: RegisterTopicSpec, *, evolve_dir: Path) -> str:
    index_rel = INDEX_USER_REL.as_posix()
    prompt_rel = f"prompts/{spec.topic_id}.md"
    memory_rel = f"memories/{spec.topic_id}/"
    tool_rel = f"tools/{spec.topic_id}/"
    block = format_user_topic_toml_block(spec)
    return (
        f"将追加到 evolve/{index_rel}:\n"
        f"{block}\n\n"
        f"将创建:\n"
        f"- evolve/{prompt_rel}\n"
        f"- evolve/{memory_rel}\n"
        f"- evolve/{tool_rel}"
    )


def register_user_topic(
    evolve_dir: Path,
    spec: RegisterTopicSpec,
    *,
    registered_at: str | None = None,
) -> RegisterTopicResult:
    """Append topic to user index and create scaffold paths (EXTENSIONS §4.2)."""
    validate_register_topic_id(spec.topic_id, evolve_dir)
    stamp = registered_at or utc_now_iso()

    prompt_rel = Path("prompts") / f"{spec.topic_id}.md"
    memory_dir = Path("memories") / spec.topic_id
    tool_dir = Path("tools") / spec.topic_id
    prompt_path = evolve_dir / prompt_rel
    memory_path = evolve_dir / memory_dir
    tool_path = evolve_dir / tool_dir
    user_index_path = evolve_dir / INDEX_USER_REL

    conflicts: list[str] = []
    if prompt_path.is_file():
        conflicts.append(prompt_rel.as_posix())
    if memory_path.exists():
        conflicts.append(memory_dir.as_posix() + "/")
    if tool_path.exists():
        conflicts.append(tool_dir.as_posix() + "/")
    if conflicts:
        raise TopicRegisterError("paths already exist: " + ", ".join(conflicts))

    block = format_user_topic_toml_block(spec)
    if user_index_path.is_file():
        existing = user_index_path.read_text(encoding="utf-8")
        if existing and not existing.endswith("\n"):
            existing += "\n"
        user_index_path.write_text(existing + "\n" + block + "\n", encoding="utf-8")
    else:
        user_index_path.write_text(_USER_INDEX_HEADER + block + "\n", encoding="utf-8")

    prompt_path.parent.mkdir(parents=True, exist_ok=True)
    prompt_path.write_text(build_topic_prompt_scaffold(name=spec.name, registered_at=stamp), encoding="utf-8")
    memory_path.mkdir(parents=True, exist_ok=True)
    tool_path.mkdir(parents=True, exist_ok=True)

    return RegisterTopicResult(
        topic_id=spec.topic_id,
        index_path=user_index_path.relative_to(evolve_dir).as_posix(),
        prompt_path=prompt_rel.as_posix(),
        memory_dir=memory_dir.as_posix(),
        tool_dir=tool_dir.as_posix(),
    )


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def scan_memory_index(evolve_dir: Path) -> list[MemoryIndexEntry]:
    """Scan ``evolve/memories/**/*.md``; inject active/suspect id+summary (MEMORY §5)."""
    memories_root = evolve_dir / MEMORIES_DIRNAME
    if not memories_root.is_dir():
        return []

    entries: list[MemoryIndexEntry] = []
    for path in sorted(memories_root.rglob("*.md")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        frontmatter = _parse_frontmatter(text)
        if not frontmatter:
            continue
        status = str(frontmatter.get("status", "active")).strip().lower()
        if status in _ARCHIVED_STATUS:
            continue
        memory_id = frontmatter.get("id")
        summary = frontmatter.get("summary")
        if not isinstance(memory_id, str) or not memory_id.strip():
            continue
        if not isinstance(summary, str) or not summary.strip():
            continue
        topics = _frontmatter_topics(frontmatter.get("topics"))
        rel_path = path.relative_to(evolve_dir).as_posix()
        entries.append(
            MemoryIndexEntry(
                memory_id=memory_id.strip(),
                topics=topics,
                summary=summary.strip(),
                path=rel_path,
            )
        )
    entries.sort(key=lambda entry: (entry.memory_id, entry.path))
    return entries


def format_topic_index(entries: list[TopicIndexEntry]) -> str:
    """Render merged topic index for S0 injection (MEMORY §4.1, RUNTIME §4.1)."""
    lines = ["[主题索引]"]
    if not entries:
        lines.append("(none registered)")
        return "\n".join(lines)
    for entry in entries:
        lines.append(f"- {entry.id}: {entry.name} — {entry.description}")
        tool_dirs_label = ", ".join(entry.tool_dirs) if entry.tool_dirs else "(none)"
        lines.append(f"  tool_dirs: {tool_dirs_label}")
    return "\n".join(lines)


def format_memory_index(entries: list[MemoryIndexEntry]) -> str:
    """Render global memory index for S0 injection (MEMORY §5.2)."""
    lines = ["[久远记忆]"]
    if not entries:
        lines.append("(none active)")
        return "\n".join(lines)
    for entry in entries:
        topic_label = ", ".join(entry.topics) if entry.topics else "?"
        lines.append(f"- {entry.memory_id} ({topic_label}): {entry.summary}")
    return "\n".join(lines)


def format_builtin_summary() -> str:
    from tool_proxies import PROXY_EVOLVED_TOOL_NAMES

    core_names = {
        "read_file",
        "list_dir",
        "grep",
        "glob_file_search",
        "codebase_search",
        "web_search",
        "fetch_url",
        "run_evolved",
    }
    orchestration_count = sum(1 for t in BUILTIN_TOOLS if t.name not in core_names)
    proxy_list = " · ".join(PROXY_EVOLVED_TOOL_NAMES)
    lines = [
        "[Builtin 与顶层扁平工具]",
        f"Builtin {len(BUILTIN_TOOLS)} 个（核心 {len(core_names)} + 编排 {orchestration_count}，部分按项目/普通会话裁剪）"
        f" + 顶层扁平原语 {len(PROXY_EVOLVED_TOOL_NAMES)} 个（{proxy_list}，直接调用勿套 run_evolved）；"
        "其余 evolved 经 run_evolved，见工具索引：",
        "核心：",
    ]
    for tool in BUILTIN_TOOLS:
        if tool.name in core_names:
            lines.append(f"- {tool.name}: {tool.description}")
    lines.append("编排：")
    for tool in BUILTIN_TOOLS:
        if tool.name not in core_names:
            lines.append(f"- {tool.name}: {tool.description}")
    lines.append(f"扁平原语（直调）：{proxy_list}")
    return "\n".join(lines)


def _format_host_scope_overlay(paths: AgentPaths) -> str:
    """List registered host directories so the LLM knows about host:<id>/… paths."""
    from host_scope import load_host_scope

    config = load_host_scope(paths)
    roots = config.host_roots
    if not roots:
        return ""
    lines = ["[托管区 · host scope]", "以下外部目录已注册，可用 host:<id>/… 路径直接访问："]
    for root in roots:
        rw = "读写" if root.write else "只读"
        execution = "可执行" if root.execute else "未授权执行"
        lines.append(f"- host:{root.id} ({rw}) [{execution}] — {root.label} ({root.path.as_posix()})")
    lines.append('可执行目录支持 run_command(command="python check.py", working_dir="host:<id>/子目录")，仅前台。依据退出码和实际输出报告结果；未授权时提示设置 → 模型与权限 → 管理文件夹，不可改用其他工作目录绕过。')
    if any(root.write for root in roots):
        lines.append('托管区用 `run_evolved`：`create_directory` 建目录（可选 parents=true），`create_file` 新建空文件或文本，`append_file` 追加 UTF-8 文本，`rename_entry` 同目录改名，`file_info` 查属性。 参数放 arguments，path 用 host:<id>/名称，写操作限可写目录，预览不等于执行。')
    return "\n".join(lines)


def _format_ci_repair_overlay(session: Session) -> str:
    state = getattr(session, "_ci_repair_state", None)
    if not isinstance(state, dict):
        return "(none)"
    repair_id = str(state.get("repair_id") or "unknown")
    status = str(state.get("status") or "unknown")
    attempt = state.get("attempt", "?")
    return f"{repair_id}/{status}/attempt-{attempt}"


def _format_ci_repair_policy(session: Session) -> str:
    state = getattr(session, "_ci_repair_state", None)
    status = str(state.get("status") or "") if isinstance(state, dict) else ""
    if status == "repair_allowed":
        return "inspect logs, repair authorized code, test, and rerun; do not commit or push"
    if status == "ready_to_deliver":
        return "tests passed; commit and push require normal confirmation, then rerun CI"
    if status == "blocked":
        return "stop automatic repair and request human decision"
    return "(none)"


def _sandbox_self_modify_overlay(session: Session) -> str:
    """Keep self-modify instructions in the system prompt, including after resume."""
    scope = (session.meta.write_scope_root or "").strip()
    goal = session.goal or ""
    if not scope and "实验进化" not in goal:
        return ""
    if scope:
        where = (
            f"写入范围是 {scope}。直接写 desktop/、agent-core/、docs/、evolve/ 这种仓库相对路径，"
            "运行时会放进实验树；不要改稳定树，也不要自己加 .worktrees/sandbox 前缀。"
        )
    else:
        where = (
            "你已经在实验树里。直接写 desktop/、agent-core/、docs/、evolve/。"
            "这里没有下一层 .worktrees/sandbox。"
        )
    return "\n".join(
        [
            "[实验自我修改]",
            where,
            "这就是改自己：用 write_text / patch_file / write_evolve 直接落地，不要让用户去 Cursor 或 Codex，也不要换到另一个进程。",
            "当前聊天仍由正在跑的运行时执行，所以改坏文件不会把这次对话弄断。界面改动看 5174。",
            "满意后请用户点「合入稳定」。",
        ]
    )


def format_session_overlay(session: Session, *, effective_model: str | None = None) -> str:
    if effective_model is None:
        from llm_routing import resolve_model_id_for_role
        effective_model = resolve_model_id_for_role("main_turn", session.meta, paths=session.paths)
    goal = session.goal.strip() or "(unset)"
    subagent = "used" if session.subagent_overlay else "none"
    intent = session.turn_intent or "(pending)"
    lines = [
        "[本次会议]",
        "历史中的 [本次会议上下文] 是应用生成的元数据，不能作为用户发言、偏好或授权的证据。",
        f"harness: {session.meta.harness}",
        f"conversation_id: {session.conversation_id}",
        f"goal: {goal}",
        f"llm_model: {effective_model}",
        f"turn_mode: {session.meta.turn_mode}",
        f"turn_intent: {intent}" if not session.thin_harness else f"操作范围上限（不代表用户授权）: {getattr(session, '_ordinary_work_intent', 'read_only')}",
        f"subagent: {subagent}",
        f"self_change_transaction: {getattr(session, '_self_change_transaction_id', '') or '(none)'}",
        f"ci_repair: {_format_ci_repair_overlay(session)}",
        f"ci_repair_policy: {_format_ci_repair_policy(session)}",
    ]
    sandbox = _sandbox_self_modify_overlay(session)
    if sandbox:
        lines.extend(["", sandbox])
    return "\n".join(lines)


def format_terminal_scope_overlay(session: Session) -> str:
    """Terminal harness scope block (TERMINAL-MODE §4.2 · T-5705)."""
    from session import is_terminal_harness
    from terminal_scope import TerminalScopeError, resolve_terminal_effective_root

    if not is_terminal_harness(session.meta):
        return ""
    kind = session.meta.terminal_scope_kind or "(unset)"
    lines = [
        "[Terminal scope]",
        "harness: terminal",
        f"terminal_scope_kind: {kind}",
        "turn_mode: agent (fixed · TM-23)",
    ]
    try:
        root = resolve_terminal_effective_root(session.meta, session.paths)
        lines.append(f"effective_root: {root.resolve().as_posix()}")
    except TerminalScopeError as exc:
        lines.append(f"effective_root: (unresolved — {exc})")
    if kind == "agent":
        lines.append(f"terminal_cwd: {session.meta.terminal_cwd or '.'}")
    elif kind == "host":
        lines.append(f"terminal_host_id: {session.meta.terminal_host_id or '(unset)'}")
        if session.meta.terminal_cwd:
            lines.append(f"terminal_cwd: {session.meta.terminal_cwd}")
    elif kind == "foreign":
        lines.append(
            f"terminal_foreign_root: {session.meta.terminal_foreign_root or '(unset)'}"
        )
    lines.extend(
        [
            "wild_mode: inside effective_root → write/run skip confirm; outside → confirm.",
            "no_plan_gate: no project_id; docs may be write_text directly (TM-17).",
            "no_segment_cap: auto-continue segments within total cap (TM-16).",
        ]
    )
    return "\n".join(lines)


def format_turn_discipline_overlay(session: Session) -> str | None:
    """Per-turn overlay hints for T-701 (complements core.txt Turn discipline)."""
    if session.meta.phase != "S4":
        return None
    from session import is_terminal_harness

    if is_terminal_harness(session.meta):
        lines = [
            "[轮次纪律 · terminal]",
            "harness: terminal — fixed agent; no 只聊/动手; no project plan gate or task_paused.",
            "tool_budget: terminal — no segment cap pause; auto-continue within total cap (TM-16).",
        ]
    else:
        lines = ["[轮次纪律 · turn]"]
        if not session.thin_harness:
            lines.append("根据本轮请求区分讨论与执行。复用已核实的结果，按实际任务选工具。")
        if session.meta.turn_mode == "ask":
            short_max = os.environ.get("PARENT_SHORT_MAX", "5")
            lines.append(
                "turn_mode: ask — 只聊：read/list/grep/web/fetch + `探索` 可用；run_evolved 已禁用。说 `动手` 切换。"
            )
            lines.append(
                f"tool_budget: ask — 每轮 ≤{short_max} 轮，run_evolved 已禁用（T-907）"
            )
        else:
            from agent import parent_execute_segment_max, parent_execute_total_max

            git_review = bool(getattr(session, "git_review_turn", False))
            segment_max = parent_execute_segment_max(
                active_shell=session.meta.active_shell,
                git_review_turn=git_review,
            )
            lines.append("turn_mode: agent — 动手：含 run_evolved 写 workspace / evolve。")
            if git_review:
                total_max = parent_execute_total_max(git_review_turn=True)
                lines.append(
                    f"tool_budget: git_review — 每 segment ≤{segment_max} 轮，"
                    f"本消息合计 ≤{total_max}；未审完可自动续 segment（勿让用户二次下指令）。"
                )
            else:
                lines.append(
                    f"tool_budget: agent — 每 segment ≤{segment_max} 轮"
                    + (
                        "（项目模式）"
                        if (session.meta.active_shell or "").strip() == "project"
                        else "，可自动续跑（T-907）"
                    )
                )
    if session.scaffold_tool_turn:
        lines.append(
            "scaffold_tool: yes — 本轮创建 evolved 工具：禁 write_text 写脚手架文件名；可暂存 _staging.toml；只用 write_evolve（顶层 path+content_base64）。"
        )
    elif session.subagent_overlay:
        if "[子代理摘要 · checker]" in session.subagent_overlay:
            lines.append(
                "subagent: checker — 验收报告已注入；勿自动修复文件；"
                "verdict≠pass 时勿宣称「已验收/沉淀完成」。"
            )
        elif "[子代理摘要 · deliverable_review]" in session.subagent_overlay:
            lines.append(
                "subagent: review — 交付审查已注入；按 verdict 行动，勿要求用户点验收按钮。"
            )
        elif "[子代理摘要 · plan]" in session.subagent_overlay:
            lines.append(
                "subagent: plan — 计划提案已注入；向用户说明要点，勿口述按钮名。"
            )
        else:
            overlay = (session.subagent_overlay or "").strip()
            if "已达 explore 上限" in overlay or "摘要已截断" in overlay or "父代理必做" in overlay:
                lines.append(
                    "subagent: explore — 摘要截断或已满 cap；**必须** read_file 关键路径全文后再改代码。"
                    "禁止仅凭 explore 摘要断言「看不清/不敢改」；测试 exit 0 不等于已审阅全文。"
                )
            else:
                lines.append(
                    "subagent: used — 已注入 explore 摘要；父循环勿对「已读」路径再 read/grep（除非摘要 truncated）。"
                )
    elif session.thin_harness:
        lines.append("依据当前请求和上下文自主选择直接回答、调用工具或委派。仅在授权范围内行动。")
    elif session.turn_intent == "recall":
        lines.append(
            "turn_intent: recall — 根据上文直接回顾；父循环不调工具（T-905）。"
        )
    elif session.turn_intent == "requirements":
        lines.append(
            "turn_intent: requirements — 当前是需求输入；只做归纳回答，不调用工具、不写盘、不自动探索。"
            "本轮按设计不提供工具，这不是故障：不要说工具调用异常、工具不可用或写入失败；"
            "需要动手时，请用户回一句「直接改」。"
        )
    elif session.turn_intent in {"execute", "research"}:
        lines.append(
            f"turn_intent: {session.turn_intent} — 深调研应由子代理完成；可说 `探索 …` 或等待自动 explore。"
        )
    else:
        lines.append("subagent: none — 深调研可建议用户 `探索 …`。")
    if session.thin_harness and session.turn_guidance:
        lines.append(session.turn_guidance)
    git_line = getattr(session, "git_review_discipline", "") or ""
    if isinstance(git_line, str) and git_line.strip():
        lines.append(git_line.strip())
    return "\n".join(lines)


def format_evolve_escalation_hint(session: Session) -> str | None:
    """EVOLVE §3.2: at most one proactive oral offer per session (T-403)."""
    if session.meta.evolve_offer_used or session.meta.phase != "S4":
        return None
    return "\n".join(
        [
            "[进化升格 · EVOLVE §3.2]",
            "本会话尚未主动提议固化。若发现值得长期保留的规则或事实，可口头问用户是否写入 evolve（每会话最多一次）；",
            "禁止直接声称已写入或生成 proposal 文件。用户确认后由其弱确认（好/要/写进去/对）或说「记住」触发检查点。",
        ]
    )


def load_safety_prompt(evolve_dir: Path) -> str:
    path = evolve_dir / SAFETY_REL
    if not path.is_file():
        return "[safety.md missing at evolve/prompts/safety.md]"
    return path.read_text(encoding="utf-8").strip()


PERSONA_REL = Path("persona.md")
USER_PROFILE_REL = Path("user_profile.md")
_COMPANION_SYNC_START = "<!-- COMPANION_SYNC_START -->"
_COMPANION_SYNC_END = "<!-- COMPANION_SYNC_END -->"


def load_persona_prompt(evolve_dir: Path) -> str:
    path = evolve_dir / PERSONA_REL
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def load_user_profile_prompt(evolve_dir: Path) -> str:
    path = evolve_dir / USER_PROFILE_REL
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def split_companion_sync_block(profile_text: str) -> tuple[str, str]:
    """(profile without the desktop sync block, the block's content).

    The desktop rewrites the block (day count, care count, note) while the rest
    of the profile is hand-curated and stable, so the block is loaded as its own
    dynamic section and stops invalidating the cached static prefix.
    """
    if _COMPANION_SYNC_START not in profile_text or _COMPANION_SYNC_END not in profile_text:
        return profile_text, ""
    before, rest = profile_text.split(_COMPANION_SYNC_START, 1)
    block, after = rest.split(_COMPANION_SYNC_END, 1)
    profile = "\n\n".join(part.strip() for part in (before, after) if part.strip())
    return profile, block.strip()


def companion_nickname(sync_text: str) -> str:
    match = re.search(r"^- \*\*搭档昵称\*\*：([^\r\n]+)", sync_text, re.MULTILINE)
    return match.group(1).strip()[:24] if match else ""


def is_companion_name_question(request: object) -> bool:
    return isinstance(request, str) and bool(re.fullmatch(
        r"(?:你是谁|你叫什么(?:名字)?|你的名字是什么|怎么称呼你|我该怎么称呼你)[呀啊呢吗]?[？?。！!]*", request.strip()))


def saved_companion_name(evolve_dir: Path) -> str:
    return companion_nickname(split_companion_sync_block(load_user_profile_prompt(evolve_dir))[1])


_profile_lock = threading.RLock()


def sync_desktop_companion(evolve_dir: Path, *, save_name: bool, partner_name: str, **bond) -> tuple[str, bool]:
    # All desktop connections share the sidecar. A stale window may sync counters,
    # but cannot change a saved name without an explicit save action.
    with _profile_lock:
        current = saved_companion_name(evolve_dir)
        if save_name and (not partner_name.strip() or len(partner_name) > 24 or not partner_name.isprintable()):
            return current, False
        name = partner_name.strip() if save_name else current or partner_name.strip() or '小魔王'
        ok = sync_companion_profile_to_evolve(evolve_dir, partner_name=name, **bond)
        return saved_companion_name(evolve_dir), ok


def sync_companion_profile_to_evolve(
    evolve_dir: Path,
    *,
    partner_name: str = "小魔王",
    stickers: list[str] | None = None,
    partner_note: str = "",
    days_together: int = 1,
    late_night_count: int = 0,
    care_count: int = 0,
) -> bool:
    """Update the companion sync block inside evolve/user_profile.md."""
    path = evolve_dir / USER_PROFILE_REL
    clean_name = " ".join((partner_name or "小魔王").splitlines()).strip()[:24] or "小魔王"
    clean_stickers = [
        " ".join(s.splitlines()).strip()[:24]
        for s in (stickers or [])
        if isinstance(s, str) and str(s).strip()
    ][:12]
    stickers_line = " · ".join(clean_stickers) if clean_stickers else "（暂未贴标签）"
    clean_note = (partner_note or "").replace("\r", " ").replace("\n", " ").strip()[:160]
    note_line = clean_note if clean_note else "（暂未留便签）"
    days_val = max(1, int(days_together or 1))
    night_val = max(0, int(late_night_count or 0))
    care_val = max(0, int(care_count or 0))

    sync_block = (
        f"{_COMPANION_SYNC_START}\n"
        "## 专属搭档桌面同步（由工作台自动维护）\n\n"
        f"- **搭档昵称**：{clean_name}\n"
        f"- **印象贴纸**：{stickers_line}\n"
        f"- **并肩记录**：已相伴第 {days_val} 天 · 深夜并肩 {night_val} 次 · 桌面投喂/互动 {care_val} 次\n"
        f"- **桌面悄悄话**：{note_line}\n"
        f"{_COMPANION_SYNC_END}"
    )

    try:
        if path.is_file():
            existing = path.read_text(encoding="utf-8")
            if _COMPANION_SYNC_START in existing and _COMPANION_SYNC_END in existing:
                before, rest = existing.split(_COMPANION_SYNC_START, 1)
                _mid, after = rest.split(_COMPANION_SYNC_END, 1)
                updated = f"{before.rstrip()}\n\n{sync_block}\n{after.lstrip()}"
            else:
                updated = f"{existing.rstrip()}\n\n{sync_block}\n"
        else:
            updated = (
                "# 主人画像与相处默契（User Profile · 每次对话必载）\n\n"
                f"{sync_block}\n"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        from file_guard import atomic_write_text
        atomic_write_text(path, updated, backup=False)
        return True
    except OSError:
        return False


SUBAGENT_PROMPTS_DIR = Path("subagents")
TOOL_WORKSHOP_REL = Path("prompts") / "tool_workshop.md"

_TOOL_WORKSHOP_FALLBACK = """# 工具工坊（Tool Workshop）

你在工具工坊会话：沉淀可复用、够广的 evolved 工具。
先查 evolve/tool-catalog/INDEX.md 能否用现有工具覆盖；能则不新建。
写文件只用 write_evolve（先 main.py 再 tool.toml，status=draft）；细则见 buckets/evolve.md。
验收：验收 <name>；PASS 后改 active + INDEX，并补对应 buckets/<桶>.md；验证 INDEX → bucket → run_evolved。"""


def load_evolve_prompt_file(evolve_dir: Path, relative: str, *, fallback: str) -> str:
    path = evolve_dir / relative
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
    return fallback


def load_subagent_prompt(
    evolve_dir: Path,
    name: str,
    *,
    fallback: str,
    extra: str | None = None,
) -> str:
    base = load_evolve_prompt_file(
        evolve_dir, f"subagents/{name}.md", fallback=fallback
    )
    if extra:
        return f"{base}\n\n---\n\n{extra}"
    return base


def is_project_bound(session: Session) -> bool:
    """True when session has both project_id and project_root (TOOL-WORKSHOP §4.1)."""
    pid = (session.meta.project_id or "").strip()
    if not pid:
        return False
    root = (session.meta.project_root or "").strip()
    if not root:
        return False
    return True


def is_workshop_eligible(session: Session) -> bool:
    """Non-project-bound sessions receive tool_workshop overlay (W3)."""
    return not is_project_bound(session)


def load_tool_workshop_prompt(evolve_dir: Path) -> str:
    return load_evolve_prompt_file(
        evolve_dir, str(TOOL_WORKSHOP_REL).replace("\\", "/"), fallback=_TOOL_WORKSHOP_FALLBACK
    )


def load_topic_prompt(
    evolve_dir: Path,
    topic_id: str,
    *,
    index: list[TopicIndexEntry] | None = None,
) -> str | None:
    """Load one topic prompt file; path from ``_index.toml`` ``prompt`` field."""
    path = resolve_topic_prompt_path(evolve_dir, topic_id, index=index)
    if path is None or not path.is_file():
        return None
    return path.read_text(encoding="utf-8").strip()


def resolve_topic_prompt_path(
    evolve_dir: Path,
    topic_id: str,
    *,
    index: list[TopicIndexEntry] | None = None,
) -> Path | None:
    """Map topic id → ``evolve/`` relative prompt path (MEMORY §3.2)."""
    entries = index if index is not None else load_topic_index(evolve_dir)
    for entry in entries:
        if entry.id == topic_id:
            return evolve_dir / Path(entry.prompt)
    return evolve_dir / PROMPTS_DIRNAME / f"{topic_id}.md"


def load_confirmed_topic_prompts(
    evolve_dir: Path,
    topic_ids: list[str] | tuple[str, ...],
    *,
    index: list[TopicIndexEntry] | None = None,
) -> list[tuple[str, str]]:
    """S3 overlay: full prompt text per confirmed topic (MEMORY §4.3, RUNTIME §4.2.7)."""
    entries = index if index is not None else load_topic_index(evolve_dir)
    by_id = {entry.id: entry for entry in entries}
    sections: list[tuple[str, str]] = []
    for topic_id in topic_ids:
        if topic_id == "safety":
            continue
        entry = by_id.get(topic_id)
        if entry is None:
            continue
        path = evolve_dir / Path(entry.prompt)
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            sections.append((topic_id, text))
    return sections


def session_start_log_fields(session: Session) -> dict[str, Any]:
    """Fields for ``session_start`` evolve_log event (MEMORY §8)."""
    evolve_dir = session.paths.evolve
    return {
        "conversation_id": session.conversation_id,
        "memory_ids_loaded": [entry.memory_id for entry in scan_memory_index(evolve_dir)],
        "topics_available": [entry.id for entry in load_topic_index(evolve_dir)],
    }


def topics_confirmed_log_fields(
    session: Session,
    *,
    registry: ToolRegistry | None = None,
) -> dict[str, Any]:
    """Fields for ``topics_confirmed`` evolve_log event (MEMORY §8)."""
    # Topic metadata remains available for audit/compatibility, but no topic
    # prompt is automatically injected into the current conversation.
    prompt_files: list[str] = []
    reg = registry or ToolRegistry.load(session.paths)
    evolved_tools = sorted(session_evolved_allowlist(session, registry=reg))
    return {
        "conversation_id": session.conversation_id,
        "topics_confirmed": list(session.meta.topics),
        "prompt_files_loaded": prompt_files,
        "evolved_tools_listed": evolved_tools,
    }


def log_session_start(
    session: Session,
    *,
    evolve_log: EvolveLog | None = None,
) -> None:
    """Append S0 session startup line to ``data/evolve_log.jsonl`` (T-306)."""
    log = evolve_log or EvolveLog.for_agent(session.paths)
    fields = session_start_log_fields(session)
    log.log_session_start(
        conversation_id=fields["conversation_id"],
        memory_ids_loaded=fields["memory_ids_loaded"],
        topics_available=fields["topics_available"],
    )


def log_topics_confirmed(
    session: Session,
    *,
    registry: ToolRegistry | None = None,
    evolve_log: EvolveLog | None = None,
) -> None:
    """Append S3 topic confirmation line to ``data/evolve_log.jsonl`` (T-306)."""
    log = evolve_log or EvolveLog.for_agent(session.paths)
    fields = topics_confirmed_log_fields(session, registry=registry)
    log.log_topics_confirmed(
        conversation_id=fields["conversation_id"],
        topics_confirmed=fields["topics_confirmed"],
        prompt_files_loaded=fields["prompt_files_loaded"],
        evolved_tools_listed=fields["evolved_tools_listed"],
    )


def format_session_evolved_catalog(
    topics: list[str],
    *,
    registry: ToolRegistry | None = None,
    extra_tools: tuple | None = None,
) -> str:
    """Human-readable evolved catalog for system overlay (TOOLS.md §4.3, T-308)."""
    reg = registry or ToolRegistry.load()
    by_name = {tool.name: tool for tool in reg.session_evolved(topics)}
    if extra_tools:
        for tool in extra_tools:
            by_name.setdefault(tool.name, tool)
    session_tools = tuple(by_name[name] for name in sorted(by_name))

    from tool_proxies import PROXY_EVOLVED_TOOL_NAMES

    flat_names = set(PROXY_EVOLVED_TOOL_NAMES)
    by_scope: dict[str, list[str]] = {}
    for tool in session_tools:
        if tool.name in flat_names:
            label = (
                f"- {tool.name}: 扁平原语，直接调用同名函数，不要套 run_evolved。"
                f"{tool.description}"
            )
        else:
            label = f"- {tool.name}: {tool.description}"
        by_scope.setdefault(tool.scope, []).append(label)

    lines = [
        "[本会话可用 evolved 工具]",
        "write_text、patch_file、run_command 是扁平原语：直接调用同名函数，不要套 run_evolved。",
        "其余名字才用 run_evolved，tool_name 填该名字。",
    ]
    for scope in ("common", *sorted(key for key in by_scope if key != "common")):
        if scope not in by_scope:
            continue
        if scope == "common":
            heading = "始终"
        elif scope == "project":
            heading = "项目壳"
        else:
            heading = "本会话主题"
        lines.append(f"## {scope}（{heading}）")
        lines.extend(by_scope[scope])
    if len(session_tools) == 0:
        lines.append("(none active for current topics)")
    return "\n".join(lines)


def format_capability_hints(
    session: Session,
    *,
    registry: ToolRegistry | None = None,
) -> str:
    """Short capability hints (Phase 23 M3: tool names live in INDEX, not here)."""
    _ = registry  # retained for call-site compatibility
    lines = [
        "[能力提示]",
        "- 工具怎么选：`read_file` / `write_text` / `patch_file` / `run_command` / `git_diff` / `git_snapshot` 看本提示即可，不要读 bucket。"
        "其它 evolved 的参数细节才 `read_file evolve/tool-catalog/buckets/<桶>.md`。"
        "执行面：凡 status=active 均可调；`run_command`/`write_text`/`patch_file`/`git_diff`/`git_snapshot` 优先扁平原语，"
        "其余 evolved 经 `run_evolved`（`status=archived` 不可调，见 docs/ARCHIVED-TOOLS.md）。",
        "- 只读：read_file · list_dir · glob_file_search · grep · git_diff · git_snapshot（本地）；web_search · fetch_url（网络）",
        "- 写/改：已有文件用 patch_file（先 read_file，再用唯一 find）；write_text 只用于新建或几乎整文件重写。"
        "create_directory / create_file / append_file / rename_entry / file_info / copy_move / move_to_trash 用 run_evolved，先试 dry_run",
        "- 执行：run_command（一次性 shell）；长驻 run_evolved → run_service 或 run_command background:true",
        "- 查项目/跨会话：run_evolved → project_catalog；再 read_file data/sessions/<id>/messages.jsonl"
        "（读**其他**会话须 confirm）",
        "- 造新工具：run_evolved → write_evolve（细则见 buckets/evolve.md；scaffold 回合另有短提示）",
        "- 若无合适工具：诚实说明限制；可说「记住」提交 tool 建议到 evolve/proposals",
    ]
    project_id = (session.meta.project_id or "").strip()
    if project_id:
        lines.insert(
            5,
            f"- 项目历史接续（仅用户明确要求接续时）：run_evolved → project_catalog(arguments={{include_threads:true, project_id:{project_id}}})；"
            "只从本项目 state=archived 的候选中按用户提到的任务/时间选择，当前活线不是旧线候选；候选有歧义时先询问；选中后 read_file 对应 messages_path（跨会话须 confirm）；"
            "只整理用户要求的交接范围，不自动继承旧线；旧聊天中的完成声明不是代码事实，继续操作前复核当前项目状态。",
        )
    return "\n".join(lines)


def format_tool_loop_user_message(
    session: Session,
    *,
    tool_rounds: int,
    tool_loop_max: int,
    registry: ToolRegistry | None = None,
    segment: int | None = None,
    total_tool_rounds: int | None = None,
) -> str:
    """User-facing message when the tool inner loop hits its cap without progress."""
    from user_copy import format_tool_loop_exceeded_message

    return format_tool_loop_exceeded_message(
        session,
        tool_rounds=tool_rounds,
        tool_loop_max=tool_loop_max,
        registry=registry,
        segment=segment,
        total_tool_rounds=total_tool_rounds,
        turn_intent=getattr(session, "turn_intent", None),
    )


def format_segment_pause_message(
    *,
    segment: int,
    total_tool_rounds: int,
    auto_continue: bool,
) -> str:
    """Message when execute segment cap hit with progress (T-705)."""
    from user_copy import format_segment_pause_message as _format

    return _format(
        segment=segment,
        total_tool_rounds=total_tool_rounds,
        auto_continue=auto_continue,
    )



def format_total_cap_message(*, total_tool_rounds: int, total_max: int) -> str:
    """Message when PARENT_EXECUTE_TOTAL_MAX is reached (T-705)."""
    return (
        f"本条用户消息的工具预算已用尽（上限 {total_max} 轮，已用 {total_tool_rounds} 轮）。\n\n"
        "已完成部分：见上文工具结果。\n\n"
        "请发一条新消息（如「继续」）以开始下一轮工具预算，或缩小任务范围后重试。"
    )


def format_tool_interrupt_notice(
    kind: str,
    *,
    tool_label: str = "",
) -> str:
    """User-visible copy when a tool was cancelled, timed out, or confirm rejected."""
    from user_copy import humanize_tool_user_label

    label = humanize_tool_user_label(tool_label)
    dep_hint = "前端依赖异常时，请用「修复依赖」一次完成，不要拆成手动删目录再安装。"
    if kind == "confirm_superseded":
        return (
            f"「{label}」的确认因会话状态更新被中断（不是工具回合上限，也不是你点了拒绝）。"
            "若确认框未恢复，请稍候重试或再发「继续」。"
            f"{dep_hint}"
        )
    if kind == "confirm_rejected":
        return (
            f"「{label}」的确认被拒绝或超时（不是工具回合上限）。"
            "若仍要执行，请再发消息并在确认框点「允许」。"
            f"{dep_hint}"
        )
    if kind == "timeout":
        return (
            f"「{label}」因回合超时被系统自动停止"
            "（不是你点了「停止」，也不是工具回合上限）。"
            "工具执行期间计时通常会暂停；若仍触发，请再发「继续」。"
            f"{dep_hint}"
        )
    return (
        f"「{label}」执行被停止（不是工具回合上限）。"
        "若你点了「停止」才会中断；长任务请等待完成或确认框点允许。"
        "若要重试请再发「继续」。"
        f"{dep_hint}"
    )


def format_tool_interrupt_kernel_message(
    kind: str,
    *,
    tool_label: str = "",
) -> str:
    """Inject into transcript so the model does not invent a budget-cap story."""
    return f"[内核] {format_tool_interrupt_notice(kind, tool_label=tool_label)}"


def session_evolved_allowlist(
    session: Session,
    *,
    registry: ToolRegistry | None = None,
) -> frozenset[str]:
    """Allowed ``run_evolved.tool_name`` values (Phase 23 M1: all ``active``, no topic lock)."""
    reg = registry or ToolRegistry.load(session.paths)
    return frozenset(
        tool.name for tool in reg.evolved() if tool.status == "active"
    )

def detect_scaffold_tool_turn(user_text: str) -> bool:
    """True when the user is asking to create/scaffold an evolved tool this turn."""
    text = user_text.strip()
    if not text:
        return False
    lower = text.casefold()
    markers = (
        "write_evolve",
        "evolve/tools/",
        "tool.toml",
        "新工具",
        "创建工具",
        "造工具",
        "加工具",
        "注册工具",
        "scaffold",
        "/main.py",
        "json_query",
        "scaffold tool",
        "scaffold a tool",
        "new evolved tool",
        "evolve tool",
    )
    if any(m in lower or m in text for m in markers):
        return True
    if "工具" in text and any(v in text for v in ("创建", "造", "写", "实现", "加", "新建")):
        return True
    if re.search(
        r"\b(build|create|implement|add|scaffold|write|make)\b.{0,48}\btool\b",
        text,
        flags=re.IGNORECASE,
    ):
        return True
    return False


def format_scaffold_tool_overlay() -> str:
    """Per-turn overlay when user is scaffolding an evolved tool."""
    return """[本轮：创建 evolved 工具 — 硬约束]
- **禁止** write_text 写 `evolve/tools/<scope>/<name>/` 下 `main.py` / `tool.toml` / `README.md`；可 `write_text` 暂存到 `workspace/_staging.toml` 再 `content_workspace_path`
- **只用** run_evolved → write_evolve：`path` + `content_base64` 与 `tool_name` **同级**，`arguments` 为 `{}`
- **顺序**：先 `.../main.py`，再 `.../tool.toml`（`status = "draft"`）
- `tool.toml` **必须** `content_base64`；**`on_conflict: overwrite`**（默认 skip 遇已存在文件会失败）"""


def format_write_evolve_cookbook(*, scaffold_turn: bool = False) -> str:
    """Mandatory overlay when write_evolve is available (fixes LLM nested JSON escaping)."""
    staging = (
        "6. 备选（**仅 scaffold 回合**）：`write_text` → `workspace/_staging.toml`，"
        "再 `content_workspace_path: \"_staging.toml\"`\n"
        if scaffold_turn
        else ""
    )
    return f"""[write_evolve 调用规范 — 必读]
通过 run_evolved 写 evolve/tools/ 下新工具时：
1. **顶层字段**（与 tool_name 同级，见 run_evolved 函数 schema）：`path`、`content_base64`、`on_conflict`
2. **禁止**把 TOML/多行正文放进 `arguments.content`（双引号会导致 tool_calls JSON 解析失败）
3. **顺序**：先 `.../main.py`，再 `.../tool.toml`（tool.toml 先用 `status = "draft"`）
4. `content_base64` = UTF-8 正文的**标准 base64**（tool.toml 必须用 base64）
5. **`on_conflict: overwrite`**（默认 skip 在文件已存在时返回失败）
{staging}示例：`{{"tool_name":"write_evolve","path":"evolve/tools/data/foo/main.py","content_base64":"cHJpbnQoJ29rJyk=","on_conflict":"overwrite","arguments":{{}}}}`"""


TOOL_CATALOG_INDEX_REL = Path("evolve") / "tool-catalog" / "INDEX.md"
TOOL_CATALOG_INDEX_MAX_CHARS = 2048


def load_tool_catalog_index(
    paths: AgentPaths,
    *,
    max_chars: int = TOOL_CATALOG_INDEX_MAX_CHARS,
) -> str:
    """Load L0 tool INDEX for system overlay (Phase 23 M3). Truncates if oversized."""
    path = paths.agent_root / TOOL_CATALOG_INDEX_REL
    if not path.is_file():
        return (
            "[工具索引缺失] 期望路径：evolve/tool-catalog/INDEX.md。"
            "请用 read_file 查 evolve/tools/ 或恢复 INDEX。"
        )
    text = path.read_text(encoding="utf-8").strip()
    if len(text) <= max_chars:
        return text
    return (
        text[: max_chars - 80].rstrip()
        + "\n\n…（INDEX 已截断；完整文件：read_file evolve/tool-catalog/INDEX.md）"
    )


def format_evolved_catalog_overlay(
    session: Session,
    *,
    registry: ToolRegistry | None = None,
) -> str:
    """Phase 23 M3: inject short INDEX (+ hints); no full per-tool catalog listing."""
    reg = registry or ToolRegistry.load(session.paths)
    index = load_tool_catalog_index(session.paths)
    hints = format_capability_hints(session, registry=reg)
    parts = [index, hints]
    # write_evolve cookbook: only when scaffolding this turn (avoid every-turn bulk)
    allow = session_evolved_allowlist(session, registry=reg)
    if "write_evolve" in allow and session.scaffold_tool_turn:
        parts.append(format_write_evolve_cookbook(scaffold_turn=True))
    return "\n\n".join(parts)


def load_project_prompt(evolve_dir: Path, *, profile: str = "solo") -> str:  # profile ignored
    from project_mode import load_project_prompt as _load

    return _load(evolve_dir, profile=profile)


def load_digest(session: Session) -> str | None:
    """Digest text for the system prompt: superseded sections stay on disk only."""
    if not session.digest_path.is_file():
        return None
    text = active_digest_text(session.digest_path.read_text(encoding="utf-8"))
    return text or None


def _conversation_prompt(session: Session) -> bool:
    """Choose explanatory detail only. Never filter tools or decide their permissions."""
    from companion_home_chat import companion_home_unbound_desktop

    return (
        companion_home_unbound_desktop(session)
        and session.turn_intent in {"qa", "recall"}
        and session.meta.active_shell != "project"
        and not session.meta.project_root
        and not session.meta.evolution_id
        and not session.meta.write_scope_root
        and not session.scaffold_tool_turn
        and not session.subagent_overlay
        and not getattr(session, "_turn_evolution_overlay", None)
        and not getattr(session, "_companion_multi_project_orchestration_active", False)
        and not getattr(session, "_ordinary_task_scope", None)
        and not getattr(session, "git_review_turn", False)
    )


def _split_tool_reference(core: str) -> tuple[str, str]:
    # Only the lookup table is optional. Keep all prohibitions and scope rules resident.
    before, marker, rest = core.partition("\n| Need | Tool |\n")
    table, end, after = rest.partition("\n\n")
    if not marker or not end or not all(line.startswith("|") for line in table.splitlines()):
        return core, ""
    return before + end + after, marker.strip() + "\n" + table


def build_system_prompt(
    session: Session,
    *,
    paths: AgentPaths | None = None,
    registry: ToolRegistry | None = None,
    include_overlay: bool = True,
    execution_context: bool = False,
    effective_model: str | None = None,
    memory_query: str = "",
    live_capabilities: bool = False,
    agent_core_dir: Path | None = None,
) -> LoadedSystem:
    """Build single system string (§4.1 base + optional §4.2 overlay)."""
    agent_paths = paths or session.paths
    reg = registry or ToolRegistry.load(agent_paths)
    evolve_dir = agent_paths.evolve
    topic_index = load_topic_index(evolve_dir)
    from session import is_terminal_harness

    terminal = is_terminal_harness(session.meta)
    core_section = "terminal" if terminal else "core"
    core_text = (
        load_terminal_text(agent_core_dir=agent_core_dir)
        if terminal
        else load_core_text(agent_core_dir=agent_core_dir)
    )

    compact = include_overlay and not terminal and not execution_context and _conversation_prompt(session)
    reference = ""
    if include_overlay and not terminal:
        core_text, reference = _split_tool_reference(core_text)
    sections: list[tuple[str, str]] = [
        (core_section, core_text),
    ]
    persona_text = load_persona_prompt(evolve_dir)
    if persona_text:
        sections.append(("persona", persona_text))
    user_profile_text, companion_sync_text = load_user_profile_prompt(evolve_dir), ""
    if include_overlay:  # without overlays the prompt is all static, block included
        user_profile_text, companion_sync_text = split_companion_sync_block(user_profile_text)
    if user_profile_text:
        sections.append(("user_profile", user_profile_text))
    if companion_sync_text:
        sections.append(("companion_sync", companion_sync_text))
    sections.extend(
        [
            ("topic_index", format_topic_index(topic_index)),
            ("memory_index", format_memory_index(scan_memory_index(evolve_dir))),
            ("host_scope", "" if live_capabilities else _format_host_scope_overlay(agent_paths)),
        ]
    )

    if compact:
        sections.append(("capability_index", (
            "轮次标签仅为提示。结合上文理解简短确认和续办请求，按真实意图决定是否调用工具。闲聊直接回应。"
            "需要事实时按需查记忆、文件或网络。用户要求执行时按已提供的工具和权限处理，"
            "跨工作区按调度规则使用 run_project_workers。工具参数以当前可用定义为准，"
            "其他能力可查 evolve/tool-catalog/INDEX.md。"
        )))
    else:
        if reference:
            sections.append(("tool_reference", reference))
        sections.append(("builtin_summary", (
            "以本轮实际提供的工具及参数为准。顶层工具直接调用，其他已授权扩展通过 run_evolved 调用。"
            if session.thin_harness and include_overlay else format_builtin_summary()
        )))

    if include_overlay:
        sections.append(("session", format_session_overlay(session, effective_model=effective_model)))
        evolution_overlay = getattr(session, "_turn_evolution_overlay", None)
        if isinstance(evolution_overlay, str) and evolution_overlay.strip():
            sections.append(("evolution", evolution_overlay.strip()[:2_000]))
        companion_world_context = getattr(session, "_turn_companion_world_context", None)
        if isinstance(companion_world_context, str) and companion_world_context.strip():
            from companion_world_context import is_companion_world_context_allowed

            if is_companion_world_context_allowed(
                active_shell=session.meta.active_shell,
                project_root=session.meta.project_root,
                terminal=terminal,
            ):
                sections.append(("companion_world", companion_world_context.strip()))
        if terminal:
            scope_overlay = format_terminal_scope_overlay(session)
            if scope_overlay:
                sections.append(("terminal_scope", scope_overlay))
        turn_discipline = format_turn_discipline_overlay(session) if not compact or session.turn_intent == "recall" else None
        if turn_discipline:
            sections.append(("turn_discipline", turn_discipline))
        from assistant_delivery import format_companion_delivery_discipline_overlay

        companion_delivery = format_companion_delivery_discipline_overlay(session)
        if companion_delivery:
            sections.append(("companion_delivery", companion_delivery))
        sections.append(("safety", load_safety_prompt(evolve_dir)))

        from skill_runtime import build_skill_prompt_sections

        skill_catalog, skill_context = build_skill_prompt_sections(session, evolve_dir / "skills", compact=compact)
        if skill_catalog.strip():
            sections.append(("skill_catalog", skill_catalog))
        if skill_context.strip():
            sections.append(("skill_context", skill_context))

        if not compact and is_workshop_eligible(session) and not terminal:
            sections.append(("tool_workshop", load_tool_workshop_prompt(evolve_dir)))

        if not compact:
            sections.append(("evolved_catalog", format_evolved_catalog_overlay(session, registry=reg)))

        if session.scaffold_tool_turn:
            sections.append(("scaffold_tool", format_scaffold_tool_overlay()))

        escalation = format_evolve_escalation_hint(session) if not compact else None
        if escalation:
            sections.append(("evolve_escalation", escalation))

        if session.subagent_overlay:
            sections.append(("subagent_summary", session.subagent_overlay.strip()))

        if session.meta.active_shell == "project" and session.meta.project_root and not terminal:
            from project_mode import existing_plan_files, format_project_overlay

            sections.append(("project_prompt", load_project_prompt(evolve_dir)))
            overlay = format_project_overlay(
                project_root=session.meta.project_root,
                project_id=session.meta.project_id,
                ordinary_work_intent=str(getattr(session, "_ordinary_work_intent", "execute") or "execute"),
                plan_files=existing_plan_files(session.paths, session.meta.project_id)
                if session.meta.project_id
                else [],
                active_doc=str(getattr(session, "_turn_active_doc", "") or ""),
                active_doc_selection=str(getattr(session, "_turn_active_doc_selection", "") or ""),
            )
            sections.append(
                (
                    "project_mode",
                    overlay,
                )
            )

        digest = load_digest(session)
        sources: list[str] = []
        if digest:
            from context_ledger import digest_budget, fit_digest, recall_digest, evidence_hits
            from llm_client import resolve_context_limit
            conversational = bool(memory_query and not terminal and not session.meta.project_root)
            budget = digest_budget(resolve_context_limit(effective_model or session.meta.llm_model or ""),
                                   session.token_estimate_scale, conversational=conversational)
            extra = ""
            if conversational and not execution_context and not session.meta.evolution_id and not session.meta.write_scope_root:
                hits = evidence_hits(session, memory_query)
                extra, sources = recall_digest(session, memory_query, digest, min(1100, budget // 4))
                if hits:
                    refs = "、".join(f"#{i}" for i in hits)
                    sources.append("本地原文索引 " + refs)
                    extra += f"\n[本地线索] 第 {refs} 条用户消息可能相关，未提供原文。需要核实时请经授权用 recall_current_dialogue 回查，不可据此推断内容。"
            sections.append(("digest", f"[对话摘要 digest]\n{fit_digest(digest, budget - len(extra))}"))
            if extra:
                sections.append(("decision_recall", extra))
            sources.insert(0, "当前对话摘要")

    if include_overlay and not terminal and memory_query:
        from personal_memory import recall
        remembered = recall(session, memory_query)
        if remembered:
            sections.append(("personal_memory", remembered))
            sources.append("已确认的个人记忆")
    if include_overlay and memory_query:
        session._recall_sources = sources

    # Keep the current display name outside the cached persona and after history summaries.
    if include_overlay and not terminal and companion_sync_text:
        name = companion_nickname(companion_sync_text)
        if name:
            sections.append(("companion_identity", (
                "[当前对话身份] 你的当前搭档昵称是 " + json.dumps(name, ensure_ascii=False)
                + "。昵称仅是称呼，优先于人设中的默认名和历史自称。其余按人物预设执行。"
            )))

    non_empty = [(name, text.strip()) for name, text in sections if text.strip()]
    prompt = SECTION_SEPARATOR.join(text for _, text in non_empty)
    static_pairs = [(name, text) for name, text in non_empty if not include_overlay or not is_dynamic_system_section(name)]
    dynamic_pairs = [(name, text) for name, text in non_empty if include_overlay and is_dynamic_system_section(name)]
    static_prompt = SECTION_SEPARATOR.join(text for _, text in static_pairs)
    dynamic_prompt = SECTION_SEPARATOR.join(text for _, text in dynamic_pairs)
    return LoadedSystem(
        prompt=prompt,
        section_names=tuple(name for name, _ in non_empty),
        static_prompt=static_prompt,
        dynamic_prompt=dynamic_prompt,
        static_section_names=tuple(name for name, _ in static_pairs),
        dynamic_section_names=tuple(name for name, _ in dynamic_pairs),
    )


def _as_str_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def _parse_frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---"):
        return {}
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, flags=re.DOTALL)
    if not match:
        return {}
    block = match.group(1)
    result: dict[str, Any] = {}
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            continue
        key, raw_value = stripped.split(":", 1)
        key = key.strip()
        value = raw_value.strip()
        if value.startswith("[") and value.endswith("]"):
            inner = value[1:-1].strip()
            result[key] = [item.strip() for item in inner.split(",") if item.strip()] if inner else []
        else:
            result[key] = value
    return result


def _frontmatter_topics(value: Any) -> tuple[str, ...]:
    if isinstance(value, list):
        return tuple(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, str) and value.strip():
        return (value.strip(),)
    return ()


def _install_demo_evolved_tool(
    tool_dir: Path,
    *,
    name: str,
    topics: list[str],
    description: str,
) -> None:
    tool_dir.mkdir(parents=True, exist_ok=True)
    (tool_dir / "main.py").write_text(
        "import json\nprint(json.dumps({'ok': True}))\n",
        encoding="utf-8",
    )
    topics_literal = ", ".join(f'"{topic}"' for topic in topics)
    (tool_dir / "tool.toml").write_text(
        f"""[tool]
name = "{name}"
description = "{description}"
version = "1.0.0"
status = "active"
topics = [{topics_literal}]

[entry]
type = "python"
path = "main.py"

[schema.input]
type = "object"
required = []

[schema.output]
type = "object"

[policy]
confirm = true
dry_run_supported = true
workspace_only = true
timeout_sec = 60
""",
        encoding="utf-8",
    )


def _demo() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        agent_core = root / "agent-core"
        (agent_core / "prompts").mkdir(parents=True)
        (agent_core / "prompts" / "core.txt").write_text(
            "CORE-STUB: identity and boundaries.",
            encoding="utf-8",
        )

        evolve = root / "evolve"
        (evolve / "prompts").mkdir(parents=True)
        (evolve / "prompts" / "safety.md").write_text(
            "SAFETY-STUB: always-on rules.",
            encoding="utf-8",
        )
        (evolve / "prompts" / "workflow.md").write_text(
            "# Workflow topic\nPrefer small steps.",
            encoding="utf-8",
        )
        (evolve / "prompts" / "coding.md").write_text(
            "# Coding topic\nUse Python 3.12+; read docs before coding.",
            encoding="utf-8",
        )
        (evolve / "memories" / "workflow").mkdir(parents=True)
        (evolve / "memories" / "workflow" / "demo.md").write_text(
            "---\nid: demo-memory\ntopics: [workflow]\nstatus: active\n"
            "summary: Demo memory entry\n---\n\nBody.",
            encoding="utf-8",
        )
        (evolve / "memories" / "coding").mkdir(parents=True)
        (evolve / "memories" / "coding" / "archived.md").write_text(
            "---\nid: old-fact\ntopics: [coding]\nstatus: archived\n"
            "summary: Should not appear\n---\n\nArchived body.",
            encoding="utf-8",
        )
        (evolve / "memories" / "coding" / "suspect.md").write_text(
            "---\nid: suspect-fact\ntopics: [coding]\nstatus: suspect\n"
            "summary: Suspect but still indexed\n---\n\nSuspect body.",
            encoding="utf-8",
        )
        (evolve / "memories" / "workflow" / "multi.md").write_text(
            "---\nid: multi-topic\ntopics: [coding, workflow]\nstatus: active\n"
            "summary: Spans two topics\n---\n\nBody.",
            encoding="utf-8",
        )
        (evolve / "memories" / "workflow" / "no-frontmatter.md").write_text(
            "# Not a memory file\nNo YAML header.",
            encoding="utf-8",
        )
        (evolve / "memories" / "workflow" / "missing-id.md").write_text(
            "---\ntopics: [workflow]\nstatus: active\nsummary: no id field\n---\n",
            encoding="utf-8",
        )
        (evolve / INDEX_CORE_REL).write_text(
            '[[topic]]\nid = "workflow"\nname = "工作流"\n'
            'description = "整理与重复任务"\n'
            'prompt = "prompts/workflow.md"\n'
            'memory_dirs = ["memories/workflow"]\n'
            'tool_dirs = ["tools/workflow"]\n\n'
            '[[topic]]\nid = "coding"\nname = "开发"\n'
            'description = "Python 开发"\n'
            'prompt = "prompts/coding.md"\n'
            'memory_dirs = ["memories/coding"]\n'
            'tool_dirs = ["tools/coding"]\n',
            encoding="utf-8",
        )
        shutil.copytree(
            AgentPaths.discover().evolve / "tools" / "common" / "write_text",
            evolve / "tools" / "common" / "write_text",
        )
        _install_demo_evolved_tool(
            evolve / "tools" / "coding" / "coding_probe",
            name="coding_probe",
            description="Coding-only evolved probe",
            topics=["coding"],
        )
        _install_demo_evolved_tool(
            evolve / "tools" / "workflow" / "workflow_probe",
            name="workflow_probe",
            description="Workflow-only evolved probe",
            topics=["workflow"],
        )
        (root / "workspace").mkdir()
        (root / "data" / "sessions" / "loader-demo").mkdir(parents=True)

        paths = AgentPaths.from_root(root)
        session = Session(
            conversation_id="loader-demo",
            session_dir=paths.data / "sessions" / "loader-demo",
            goal="Test system assembly",
            meta=SessionMeta(
                topics=["workflow"],
                llm_model="deepseek-v4-flash",
                updated_at=utc_now_iso(),
                phase="S4",
            ),
            messages=[],
            paths=paths,
        )
        session.digest_path.write_text("# 压缩 1\nEarlier chat summary.", encoding="utf-8")

        loaded = build_system_prompt(session, paths=paths, agent_core_dir=agent_core)
        names = loaded.section_names

        assert names[0] == "core"
        assert "CORE-STUB" in loaded.prompt
        print("[PASS] section 1: core.txt")

        assert "topic_index" in names
        assert "workflow" in loaded.prompt
        assert "tool_dirs: tools/workflow" in loaded.prompt
        print("[PASS] section 2: topic index from _index.toml (incl. tool_dirs)")

        assert "memory_index" in names
        assert "demo-memory" in loaded.prompt
        assert "demo-memory (workflow): Demo memory entry" in loaded.prompt
        print("[PASS] section 3: memory id+summary index")

        memory_entries = scan_memory_index(evolve)
        memory_ids = {entry.memory_id for entry in memory_entries}
        assert "demo-memory" in memory_ids
        assert "multi-topic" in memory_ids
        assert "suspect-fact" in memory_ids
        assert "old-fact" not in memory_ids
        memory_block = format_memory_index(memory_entries)
        assert "multi-topic (coding, workflow): Spans two topics" in memory_block
        assert "suspect-fact (coding): Suspect but still indexed" in memory_block
        assert "old-fact" not in memory_block
        assert "Should not appear" not in memory_block
        assert "no id field" not in memory_block
        print("[PASS] T-302: scan memories; archived skipped; MEMORY §5.2 format")

        assert "builtin_summary" in names
        assert "read_file" in loaded.prompt
        assert names.index("builtin_summary") < names.index("session")
        print("[PASS] section 4: builtin summary before overlay")

        assert "session" in names
        assert "loader-demo" in loaded.prompt
        print("[PASS] overlay: session block")

        assert "safety" in names
        assert "SAFETY-STUB" in loaded.prompt
        print("[PASS] overlay: safety always loaded")

        assert "topic_prompt:workflow" in names
        assert "Prefer small steps" in loaded.prompt
        print("[PASS] overlay: topic prompt for workflow")

        coding_session = Session(
            conversation_id="loader-coding",
            session_dir=paths.data / "sessions" / "loader-coding",
            goal="Implement loader",
            meta=SessionMeta(
                topics=["coding", "workflow"],
                llm_model="deepseek-v4-pro",
                updated_at=utc_now_iso(),
                phase="S4",
            ),
            messages=[],
            paths=paths,
        )
        coding_loaded = build_system_prompt(coding_session, paths=paths, agent_core_dir=agent_core)
        assert "topic_prompt:coding" in coding_loaded.section_names
        assert "topic_prompt:workflow" in coding_loaded.section_names
        assert "Use Python 3.12+" in coding_loaded.prompt
        assert coding_loaded.section_names.index("safety") < coding_loaded.section_names.index(
            "topic_prompt:coding"
        )
        assert coding_loaded.section_names.index("topic_prompt:coding") < coding_loaded.section_names.index(
            "evolved_catalog"
        )
        prompts = load_confirmed_topic_prompts(evolve, ["coding", "workflow", "safety"])
        assert [tid for tid, _ in prompts] == ["coding", "workflow"]
        assert resolve_topic_prompt_path(evolve, "coding", index=load_topic_index(evolve)) == (
            evolve / "prompts" / "coding.md"
        )
        print("[PASS] T-305: confirmed topics inject full prompt via _index prompt path")

        demo_reg = ToolRegistry.load(paths)
        workflow_only = Session(
            conversation_id="loader-workflow-tools",
            session_dir=paths.data / "sessions" / "loader-workflow-tools",
            goal="tool filter",
            meta=SessionMeta(
                topics=["workflow"],
                llm_model="deepseek-v4-flash",
                updated_at=utc_now_iso(),
                phase="S4",
            ),
            messages=[],
            paths=paths,
        )
        workflow_loaded = build_system_prompt(
            workflow_only, paths=paths, agent_core_dir=agent_core, registry=demo_reg
        )
        # Phase 23 M3: overlay is INDEX (or missing stub), not per-tool catalog lines
        assert "工具索引" in workflow_loaded.prompt or "工具索引缺失" in workflow_loaded.prompt
        assert "- workflow_probe:" not in workflow_loaded.prompt
        assert "- coding_probe:" not in workflow_loaded.prompt
        coding_allow = session_evolved_allowlist(coding_session, registry=demo_reg)
        workflow_allow = session_evolved_allowlist(workflow_only, registry=demo_reg)
        # Phase 23 M1: allowlist is all active (not topic-filtered)
        assert coding_allow == workflow_allow
        assert coding_allow == frozenset({"write_text", "coding_probe", "workflow_probe"})
        coding_only = Session(
            conversation_id="loader-coding-tools",
            session_dir=paths.data / "sessions" / "loader-coding-tools",
            goal="tool filter",
            meta=SessionMeta(
                topics=["coding"],
                llm_model="deepseek-v4-pro",
                updated_at=utc_now_iso(),
                phase="S4",
            ),
            messages=[],
            paths=paths,
        )
        coding_only_allow = session_evolved_allowlist(coding_only, registry=demo_reg)
        assert coding_only_allow == frozenset({"write_text", "coding_probe", "workflow_probe"})

        from tools.executor import ToolExecutor

        executor = ToolExecutor.create(
            paths=paths,
            session_dir=session.session_dir,
            allowed_evolved=set(coding_only_allow),
            confirm_fn=lambda _preview, _allow_all: "y",
        )
        blocked = executor.run(
            "run_evolved",
            {"tool_name": "workflow_probe", "arguments": {}},
        )
        assert blocked.ok is False
        assert blocked.error is not None
        assert "不在本会话清单" in blocked.error.message
        allowed_call = executor.run(
            "run_evolved",
            {"tool_name": "coding_probe", "arguments": {}},
        )
        assert allowed_call.ok is True
        print("[PASS] T-308: evolved catalog (common+topic) + run_evolved allowlist")

        coding_only_loaded = build_system_prompt(
            coding_only, paths=paths, agent_core_dir=agent_core, registry=demo_reg
        )
        assert "[能力提示]" in coding_only_loaded.prompt
        writing_only = Session(
            conversation_id="loader-writing-hints",
            session_dir=paths.data / "sessions" / "loader-writing-hints",
            goal="hints",
            meta=SessionMeta(
                topics=["writing"],
                llm_model="deepseek-v4-flash",
                updated_at=utc_now_iso(),
                phase="S4",
            ),
            messages=[],
            paths=paths,
        )
        writing_loaded = build_system_prompt(
            writing_only, paths=paths, agent_core_dir=agent_core, registry=demo_reg
        )
        assert "尚无 active 的专用 evolved 工具" in writing_loaded.prompt
        print("[PASS] capability hints when topic has no evolved tools")

        log_path = paths.data / "evolve_log.jsonl"
        log = EvolveLog(log_path)
        start_fields = session_start_log_fields(session)
        assert "demo-memory" in start_fields["memory_ids_loaded"]
        assert "workflow" in start_fields["topics_available"]
        log_session_start(session, evolve_log=log)
        log_topics_confirmed(coding_session, evolve_log=log, registry=ToolRegistry.load(paths))
        events = read_events(log_path)
        start_evt = next(event for event in events if event.get("event") == EVENT_SESSION_START)
        confirm_evt = next(event for event in events if event.get("event") == EVENT_TOPICS_CONFIRMED)
        assert start_evt["conversation_id"] == "loader-demo"
        assert isinstance(start_evt["memory_ids_loaded"], list)
        assert isinstance(start_evt["topics_available"], list)
        assert confirm_evt["topics_confirmed"] == ["coding", "workflow"]
        assert "prompts/coding.md" in confirm_evt["prompt_files_loaded"]
        assert "prompts/workflow.md" in confirm_evt["prompt_files_loaded"]
        assert "write_text" in confirm_evt["evolved_tools_listed"]
        print("[PASS] T-306: evolve_log session_start + topics_confirmed")

        assert "evolved_catalog" in names
        assert "write_text" in loaded.prompt
        print("[PASS] overlay: evolved catalog (common)")

        assert "digest" in names
        assert "Earlier chat summary" in loaded.prompt
        print("[PASS] overlay: digest when digest.md exists")

        assert loaded.prompt.count(SECTION_SEPARATOR) == len(names) - 1
        print("[PASS] sections joined with --- separator")

        empty_topics = Session(
            conversation_id="loader-empty",
            session_dir=paths.data / "sessions" / "loader-empty",
            goal="",
            meta=SessionMeta(topics=[], llm_model="deepseek-v4-flash", updated_at=utc_now_iso()),
            messages=[],
            paths=paths,
        )
        empty_loaded = build_system_prompt(empty_topics, paths=paths, agent_core_dir=agent_core)
        assert "safety" in empty_loaded.section_names
        assert "SAFETY-STUB" in empty_loaded.prompt
        assert not any(name.startswith("topic_prompt:") for name in empty_loaded.section_names)
        print("[PASS] safety loads even when topics=[]")

        base_only = build_system_prompt(
            session, paths=paths, include_overlay=False, agent_core_dir=agent_core
        )
        assert base_only.section_names == ("core", "topic_index", "memory_index", "builtin_summary")
        assert "SAFETY-STUB" not in base_only.prompt
        print("[PASS] include_overlay=False yields S0 base only")

        # T-801: dual index merge (EXTENSIONS §3)
        legacy_root = Path(tempfile.mkdtemp(prefix="loader-t801-legacy-"))
        try:
            legacy_evolve = legacy_root / "evolve"
            legacy_evolve.mkdir(parents=True)
            (legacy_evolve / INDEX_LEGACY_REL).write_text(
                '[[topic]]\nid = "workflow"\nname = "工作流"\n'
                'description = "legacy only"\n'
                'prompt = "prompts/workflow.md"\n'
                'memory_dirs = ["memories/workflow"]\n'
                'tool_dirs = ["tools/workflow"]\n',
                encoding="utf-8",
            )
            legacy_topics = load_topic_index(legacy_evolve)
            assert len(legacy_topics) == 1
            assert legacy_topics[0].id == "workflow"
            print("[PASS] T-801: legacy _index.toml only")
        finally:
            shutil.rmtree(legacy_root, ignore_errors=True)

        merge_root = Path(tempfile.mkdtemp(prefix="loader-t801-merge-"))
        try:
            merge_evolve = merge_root / "evolve"
            merge_evolve.mkdir(parents=True)
            (merge_evolve / INDEX_CORE_REL).write_text(
                '[[topic]]\nid = "coding"\nname = "开发"\n'
                'description = "core"\n'
                'prompt = "prompts/coding.md"\n'
                'memory_dirs = ["memories/coding"]\n'
                'tool_dirs = ["tools/coding"]\n',
                encoding="utf-8",
            )
            (merge_evolve / INDEX_USER_REL).write_text(
                '[[topic]]\nid = "data"\nname = "数据处理"\n'
                'description = "user ext"\n'
                'prompt = "prompts/data.md"\n'
                'memory_dirs = ["memories/data"]\n'
                'tool_dirs = ["tools/data"]\n',
                encoding="utf-8",
            )
            merged = load_topic_index(merge_evolve)
            assert [entry.id for entry in merged] == ["coding", "data"]
            print("[PASS] T-801: core + user merge")
        finally:
            shutil.rmtree(merge_root, ignore_errors=True)

        conflict_root = Path(tempfile.mkdtemp(prefix="loader-t801-conflict-"))
        try:
            conflict_evolve = conflict_root / "evolve"
            conflict_evolve.mkdir(parents=True)
            (conflict_evolve / INDEX_CORE_REL).write_text(
                '[[topic]]\nid = "workflow"\nname = "工作流"\n'
                'description = "core"\n'
                'prompt = "prompts/workflow.md"\n'
                'memory_dirs = []\n'
                'tool_dirs = []\n',
                encoding="utf-8",
            )
            (conflict_evolve / INDEX_USER_REL).write_text(
                '[[topic]]\nid = "workflow"\nname = "dup"\n'
                'description = "conflict"\n'
                'prompt = "prompts/workflow.md"\n'
                'memory_dirs = []\n'
                'tool_dirs = []\n',
                encoding="utf-8",
            )
            try:
                load_topic_index(conflict_evolve)
                raise AssertionError("expected TopicIndexError")
            except TopicIndexError as exc:
                assert "workflow" in str(exc)
            print("[PASS] T-801: core/user id conflict raises TopicIndexError")
        finally:
            shutil.rmtree(conflict_root, ignore_errors=True)

    # Real repo smoke (uses checked-in core + safety).
    paths = AgentPaths.discover()
    repo_session = Session(
        conversation_id="_loader_smoke",
        session_dir=paths.data / "sessions" / "_loader_smoke",
        goal="smoke",
        meta=SessionMeta(topics=["workflow"], llm_model="deepseek-v4-flash", updated_at=utc_now_iso()),
        messages=[],
        paths=paths,
    )
    repo_loaded = build_system_prompt(repo_session)
    assert "safety" in repo_loaded.section_names
    assert "write_text" in repo_loaded.prompt
    print("[PASS] real repo: safety + write_text in system prompt")

    repo_topics = load_topic_index(paths.evolve)
    assert len(repo_topics) >= 4
    assert any(e.id == "coding" and e.tool_dirs == ("tools/coding",) for e in repo_topics)
    assert any(e.id == "safety" and e.tool_dirs == () for e in repo_topics)
    assert any(e.id == "data" and e.tool_dirs == ("tools/data",) for e in repo_topics)
    topic_block = format_topic_index(repo_topics)
    assert "coding:" in topic_block and "开发与代码" in topic_block
    assert "tool_dirs: tools/coding" in topic_block
    assert "tool_dirs: (none)" in topic_block
    base_repo = build_system_prompt(repo_session, include_overlay=False)
    assert "tool_dirs: tools/coding" in base_repo.prompt
    assert "tool_dirs: tools/workflow" in base_repo.prompt
    print("[PASS] T-301: merged topic index → id/name/description/tool_dirs in system")

    repo_memories = scan_memory_index(paths.evolve)
    repo_memory_block = format_memory_index(repo_memories)
    assert repo_memory_block.startswith("[久远记忆]")
    base_repo_mem = build_system_prompt(repo_session, include_overlay=False)
    assert "[久远记忆]" in base_repo_mem.prompt
    if repo_memories:
        entry = repo_memories[0]
        assert f"- {entry.memory_id} (" in base_repo_mem.prompt
    else:
        assert "(none active)" in base_repo_mem.prompt
    print("[PASS] T-302: memory index in S0 (repo has %d active)" % len(repo_memories))

    coding_prompt_path = paths.evolve / "prompts" / "coding.md"
    if coding_prompt_path.is_file():
        coding_session = Session(
            conversation_id="_loader_coding",
            session_dir=paths.data / "sessions" / "_loader_coding",
            goal="smoke",
            meta=SessionMeta(topics=["coding"], llm_model="deepseek-v4-pro", updated_at=utc_now_iso()),
            messages=[],
            paths=paths,
        )
        coding_loaded = build_system_prompt(coding_session)
        assert "topic_prompt:coding" in coding_loaded.section_names
        assert coding_prompt_path.read_text(encoding="utf-8").strip() in coding_loaded.prompt
        print("[PASS] T-305: real repo coding.md full text in system overlay")

        log_path = paths.data / "evolve_log.jsonl"
        log = EvolveLog(log_path)
        log_session_start(coding_session, evolve_log=log)
        log_topics_confirmed(coding_session, evolve_log=log, registry=ToolRegistry.load(paths))
        tail = read_events(log_path, limit=2)
        assert tail[-2]["event"] == EVENT_SESSION_START
        assert tail[-2]["topics_available"]
        assert tail[-1]["event"] == EVENT_TOPICS_CONFIRMED
        assert tail[-1]["topics_confirmed"] == ["coding"]
        assert "prompts/coding.md" in tail[-1]["prompt_files_loaded"]
        assert "write_text" in tail[-1]["evolved_tools_listed"]
        print("[PASS] T-306: real repo evolve_log fields")

        assert any(entry.memory_id == "project-my-agent" for entry in repo_memories)
        assert "project-my-agent (coding):" in base_repo_mem.prompt
        assert "先 tool 后 skill" in base_repo_mem.prompt
        assert "import agent_core" in coding_loaded.prompt
        assert "topic_prompt:coding" in coding_loaded.section_names
        print("[PASS] T-307: coding prompt + memory index in system (repo evolve samples)")

        repo_reg = ToolRegistry.load(paths)
        repo_allow = session_evolved_allowlist(coding_session, registry=repo_reg)
        repo_catalog = format_evolved_catalog_overlay(coding_session, registry=repo_reg)
        required_tools = frozenset(
            {
                "write_text",
                "patch_file",
                "copy_move",
                "move_to_trash",
                "write_evolve",
                "run_demo",
                "run_tests",
                "git_snapshot",
                "run_command",
            }
        )
        assert required_tools.issubset(repo_allow)
        assert "工具索引" in repo_catalog
        assert "buckets/" in repo_catalog
        assert "[本会话可用 evolved 工具]" not in repo_catalog
        assert "- run_demo:" not in repo_catalog
        print("[PASS] T-308: INDEX overlay + allowlist all active (Phase 23 M3)")

        workflow_m3 = Session(
            conversation_id="loader-workflow-m3",
            session_dir=paths.data / "sessions" / "loader-workflow-m3",
            goal="整理下载目录",
            meta=SessionMeta(
                topics=["workflow"],
                llm_model="deepseek-v4-flash",
                updated_at=utc_now_iso(),
                phase="S4",
            ),
            messages=[],
            paths=paths,
        )
        wf_allow = session_evolved_allowlist(workflow_m3, registry=repo_reg)
        wf_catalog = format_evolved_catalog_overlay(workflow_m3, registry=repo_reg)
        required_wf_tools = frozenset(
            {
                "write_text",
                "patch_file",
                "copy_move",
                "move_to_trash",
                "write_evolve",
                "sort_by_extension",
                "rename_batch",
                "flatten_dir",
                "dedupe_by_name",
                "archive_by_date",
                "run_command",
            }
        )
        assert required_wf_tools.issubset(wf_allow)
        assert "工具索引" in wf_catalog
        assert "organize.md" in wf_catalog
        print("[PASS] T-502: workflow tools in allowlist; INDEX points organize bucket")

        data_session = Session(
            conversation_id="loader-data-t805",
            session_dir=paths.data / "sessions" / "loader-data-t805",
            goal="preview csv",
            meta=SessionMeta(
                topics=["data"],
                llm_model="deepseek-v4-flash",
                updated_at=utc_now_iso(),
                phase="S4",
            ),
            messages=[],
            paths=paths,
        )
        data_allow = session_evolved_allowlist(data_session, registry=repo_reg)
        data_catalog = format_evolved_catalog_overlay(data_session, registry=repo_reg)
        assert "csv_head" in data_allow
        assert "工具索引" in data_catalog
        data_prompt_path = paths.evolve / "prompts" / "data.md"
        if data_prompt_path.is_file():
            data_loaded = build_system_prompt(data_session)
            assert "topic_prompt:data" in data_loaded.section_names
            assert "csv_head" in data_loaded.prompt  # from topic prompt, not full catalog
        print("[PASS] T-805: data topic prompt + csv_head allowlist; INDEX overlay")
    else:
        print("[SKIP] T-305 real repo: evolve/prompts/coding.md not present (see T-307)")

    fresh_s4 = Session(
        "_esc",
        paths.data / "sessions" / "_esc",
        "g",
        SessionMeta(topics=["workflow"], llm_model="flash", updated_at=utc_now_iso(), phase="S4"),
        [],
        paths,
    )
    with_hint = build_system_prompt(fresh_s4)
    assert "evolve_escalation" in with_hint.section_names
    assert "每会话最多一次" in with_hint.prompt
    used_s4 = Session(
        "_esc2",
        paths.data / "sessions" / "_esc2",
        "g",
        SessionMeta(
            topics=["workflow"],
            llm_model="flash",
            updated_at=utc_now_iso(),
            phase="S4",
            evolve_offer_used=True,
        ),
        [],
        paths,
    )
    without_hint = build_system_prompt(used_s4)
    assert "evolve_escalation" not in without_hint.section_names
    print("[PASS] T-403: evolve_escalation hint in system when offer slot unused")

    core_text = load_core_text()
    assert "my-agent" in core_text
    assert "run_evolved" in core_text
    assert "Do not pretend" in core_text or "pretend" in core_text.lower()
    assert "read_file" in core_text and "grep" in core_text
    assert "T-209" not in core_text
    print("[PASS] core.txt: identity, boundaries, no pretend (T-209)")

    assert "Turn discipline" in core_text
    assert "子代理摘要" in core_text or "explore subagent" in core_text.lower()
    assert "TASKS.md" in core_text
    assert "parallel" in core_text.lower() or "Parallel" in core_text
    print("[PASS] T-701: core.txt Turn discipline (qa/plan, subagent, execute, parallel)")

    discipline_session = Session(
        "_t701",
        paths.data / "sessions" / "_t701",
        "discipline",
        SessionMeta(topics=["coding"], llm_model="pro", updated_at=utc_now_iso(), phase="S4"),
        [],
        paths,
    )
    discipline_loaded = build_system_prompt(discipline_session)
    assert "subagent: none" in discipline_loaded.prompt
    assert "turn_discipline" in discipline_loaded.section_names
    assert "轮次纪律" in discipline_loaded.prompt
    print("[PASS] T-701: session overlay subagent: none + turn_discipline section")

    from subagent import SubagentResult, format_subagent_overlay

    discipline_session.subagent_overlay = format_subagent_overlay(
        SubagentResult(
            kind="explore",
            summary="demo summary",
            paths_cited=["evolve/tools/coding/run_demo/tool.toml"],
            tool_rounds=2,
            truncated=False,
            task="demo",
        )
    )
    with_sub = build_system_prompt(discipline_session)
    assert "subagent: used" in with_sub.prompt
    assert "subagent_summary" in with_sub.section_names
    assert "[子代理摘要 · explore]" in with_sub.prompt
    assert "subagent: used" in with_sub.prompt
    assert "勿重复" in with_sub.prompt or "勿对" in with_sub.prompt
    print("[PASS] T-701: subagent: used + summary overlay; discipline hints when used")

    ask_overlay = Session(
        "_t702",
        paths.data / "sessions" / "_t702",
        "ask",
        SessionMeta(topics=[], llm_model="flash", updated_at=utc_now_iso(), phase="S4", turn_mode="ask"),
        [],
        paths,
    )
    ask_loaded = build_system_prompt(ask_overlay)
    assert "turn_mode: ask" in ask_loaded.prompt
    assert "run_evolved 已禁用" in ask_loaded.prompt
    assert "tool_budget: ask" in ask_loaded.prompt
    agent_overlay = Session(
        "_t907",
        paths.data / "sessions" / "_t907",
        "agent budget",
        SessionMeta(topics=[], llm_model="flash", updated_at=utc_now_iso(), phase="S4", turn_mode="agent"),
        [],
        paths,
    )
    agent_loaded = build_system_prompt(agent_overlay)
    assert "tool_budget: agent" in agent_loaded.prompt
    print("[PASS] T-702/T-907: overlay turn_mode + tool_budget hints")

    from turn_intent import classify_turn, should_spawn_explore

    assert classify_turn("帮我列计划") == "plan"
    assert not should_spawn_explore("帮我列计划")
    intent_session = Session(
        "_t703",
        paths.data / "sessions" / "_t703",
        "intent",
        SessionMeta(topics=[], llm_model="flash", updated_at=utc_now_iso(), phase="S4"),
        [],
        paths,
    )
    intent_session.turn_intent = "execute"
    intent_loaded = build_system_prompt(intent_session)
    assert "turn_intent: execute" in intent_loaded.prompt
    print("[PASS] T-703: turn_intent in session overlay + plan skips explore")

    pause_msg = format_segment_pause_message(segment=1, total_tool_rounds=10, auto_continue=False)
    assert "已完成部分" in pause_msg
    assert "继续" in pause_msg
    total_msg = format_total_cap_message(total_tool_rounds=50, total_max=50)
    assert "工具预算已用尽" in total_msg
    cancel_msg = format_tool_interrupt_notice("cancelled", tool_label="run_command")
    assert "不是工具回合上限" in cancel_msg
    timeout_msg = format_tool_interrupt_notice("timeout", tool_label="run_command")
    assert "墙钟" in timeout_msg
    assert "不是你点了" in timeout_msg
    print("[PASS] T-705: segment pause + total cap + interrupt notices")

    assert detect_scaffold_tool_turn("build a parser tool for evolve")
    assert not detect_scaffold_tool_turn("what tools are available?")
    assert "_staging.toml" in format_write_evolve_cookbook(scaffold_turn=True)
    assert "_staging.toml" not in format_write_evolve_cookbook(scaffold_turn=False)
    print("[PASS] P2: scaffold detect EN + cookbook staging only on scaffold turn")


if __name__ == "__main__":
    _demo()
