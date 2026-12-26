"""Local work-card and overview intent checks. These do not execute project work."""
from __future__ import annotations

import re
from typing import Any


def _is_explicit_work_card_receipt_continue(user_text: str) -> bool:
    """Only a standalone affirmative request, never an inferred or quoted action."""
    if type(user_text) is not str:
        return False
    return re.fullmatch(
        r"\s*(?:请|请帮我|帮我|麻烦)?继续恢复(?:当前会话的|本会话的)?工作卡(?:片)?(?:吧|一下)?[。！？!?]?\s*",
        user_text,
    ) is not None


def _explicit_project_card_refresh(user_text: str) -> str | None:
    """Locally recognize a few exact, standalone refresh phrasings; never infer scope."""
    if type(user_text) is not str:
        return None
    project = r"([A-Za-z0-9][A-Za-z0-9._-]{0,63})"
    patterns = (
        r"(?:请|请帮我|帮我)?刷新项目工作卡[ \t]+" + project,
        r"(?:请|请帮我|帮我)?把项目[ \t]+" + project + r"[ \t]*的工作卡(?:重新发一遍|再发一次|重新发一次|再发一遍)",
        r"(?:请|请帮我|帮我)?(?:看看|查看)项目[ \t]+" + project + r"[ \t]*的?最新工作卡",
    )
    match = next((m for pattern in patterns if (m := re.fullmatch(
        r"[ \t]*" + pattern + r"[。！!]?[ \t]*", user_text))), None)
    if match is None:
        return None
    from project_mode import normalize_project_id
    try:
        project_id = normalize_project_id(match.group(1))
        return project_id if project_id == match.group(1) else None
    except Exception:
        return None


def _is_multi_project_card_refresh(user_text: str) -> bool:
    if type(user_text) is not str:
        return False
    pid = r"[a-z][a-z0-9-]{0,63}"
    multiple = pid + r"[ \t]*(?:和|与|以及|、)[ \t]*" + pid
    return re.fullmatch(
        r"[ \t]*(?:请|请帮我|帮我)?(?:看看|查看)项目[ \t]+" + multiple
        + r"[ \t]*的?最新工作卡[。！!]?[ \t]*", user_text) is not None


def _is_explicit_work_card_lookup(user_text: str) -> bool:
    """Recognize only a standalone, affirmative historical work-card lookup."""
    if type(user_text) is not str:
        return False
    text = user_text.strip()
    if text.endswith(("。", "？", "！", ".", "?", "!")):
        text = text[:-1].rstrip()
    result_question_suffix = "\uff0c\u7ed3\u679c\u5982\u4f55"
    if text.endswith(result_question_suffix):
        text = text[:-len(result_question_suffix)].rstrip()
    # Do not interpret quoted speech, multiple clauses, or potentially mixed actions.
    if (not text or len(text) > 300 or re.search(r"[\r\n，,；;：:、。！？!?\"'`“”‘’「」『』<>]", text)
            or re.search(r"不要|不必|不用|别|不找|不是|取消|创建|新建|生成|修改|更改|编辑|删除|移除|执行|运行|发送|打开|并|然后|以及|同时|顺便|接着|上传|下载|发布|提交|启动|重启|备份|写入|覆盖", text)):
        return False
    return re.fullmatch(
        r"(?:请|请帮我|帮我|麻烦|麻烦帮我)?(?:找回|查找)"
        r"(?:之前|以前|历史|过去|上次)(?:的|那张|那份|那一张)?"
        r"(?:关于[^\s]{1,100}的)?工作卡(?:片)?(?:吧|一下)?", text,
    ) is not None


def _is_explicit_work_record_lookup(user_text: str) -> bool:
    """Route explicit historical project/record lookups, not conversational recap."""
    text = (user_text or "").strip()
    if not text:
        return False
    from turn_intent import classify_turn

    # Preserve execution and every other established intent route.
    if classify_turn(text) == "execute":
        return False
    lower = text.casefold()
    has_historical_scope = any(marker in lower for marker in (
        "之前", "以前", "过去", "历史", "上次", "以往", "旧项目",
        "recorded", "previous", "prior", "past", "historical", "history",
    ))
    has_explicit_record_scope = any(marker in lower for marker in (
        "工作记录", "项目记录", "事项记录", "任务记录", "work record",
        "work-record", "project record", "task record", "mission log",
        "mission-log", "work item", "work-item",
    ))
    has_project_or_item_scope = any(marker in lower for marker in (
        "项目", "事项", "project", "work item", "work-item", "task",
    ))
    asks_for_record = any(marker in lower for marker in (
        "记录", "回查", "检索", "查", "找", "recap", "summarize",
        "requirements", "retrieve", "look up",
    ))
    asks_about_past_work = any(marker in lower for marker in (
        "做了什么", "做过什么", "完成了什么", "有哪些", "哪些事项",
        "项目进展", "项目结果", "之前做的", "以前做的", "what did",
        "what was done", "what we did", "completed", "deliverables",
    ))
    return has_historical_scope and (
        (has_explicit_record_scope and asks_for_record)
        or (has_project_or_item_scope and asks_about_past_work)
    )



def _is_explicit_all_projects_work_overview(user_text: str) -> bool:
    """Conservative full-message match; never infer project scope from model text."""
    if not isinstance(user_text, str) or not user_text.strip():
        return False
    text = user_text.strip()
    if any(mark in text for mark in ('"', "'", "`", "“", "”", "‘", "’", "「", "」", "『", "』", ">")):
        return False
    normalized = re.sub(r"[\s，。！？、；：,.!?;:（）()【】\[\]{}]+", "", text)
    return re.fullmatch(
        r"(?:请给我|给我|请帮我查看|请查看|帮我查看|查看|请展示|展示|请|帮我|看看|看一下)?"
        r"(?:所有|全部)项目(?:的)?(?:工作概况|工作整体概况|工作总体概况|工作总览)"
        r"(?:吧|吗|呢|一下)?", normalized,
    ) is not None



def _semantic_project_name_occurs_once(text: str, name: str) -> bool:
    """Require one exact occurrence, preserving ASCII identifier token boundaries."""
    ascii_identifier = re.compile(r"[A-Za-z0-9_-]")
    occurrences = 0
    for match in re.finditer(re.escape(name), text):
        left_is_identifier = bool(name and name[0].isascii() and ascii_identifier.fullmatch(name[0]))
        right_is_identifier = bool(name and name[-1].isascii() and ascii_identifier.fullmatch(name[-1]))
        if (left_is_identifier and match.start() > 0
                and ascii_identifier.fullmatch(text[match.start() - 1])):
            continue
        if (right_is_identifier and match.end() < len(text)
                and ascii_identifier.fullmatch(text[match.end()])):
            continue
        occurrences += 1
    return occurrences == 1


def _resolve_semantic_project_names(session: Any, names: Any, user_text: str) -> list[str] | None:
    """Resolve exact model-extracted names against the local trusted project-session index."""
    if (type(names) is not tuple or not 1 <= len(names) <= 6
            or type(user_text) is not str):
        return None
    try:
        from paths import read_agent_state_payload
        from project_mode import normalize_project_id, project_dir
        from project_switch import PROJECT_SESSIONS_KEY, read_project_sessions

        raw = read_agent_state_payload(session.paths).get(PROJECT_SESSIONS_KEY)
        mapping = read_project_sessions(session.paths)
        if (type(raw) is not dict or raw != mapping or not mapping
                or any(normalize_project_id(pid) != pid for pid in mapping)):
            return None
        name_to_ids: dict[str, set[str]] = {}
        for project_id in mapping:
            # The canonical ID comes only from the local project_sessions index.
            name_to_ids.setdefault(project_id, set()).add(project_id)
            try:
                local_name = project_dir(session.paths, project_id).name
            except Exception:
                continue
            if isinstance(local_name, str) and local_name:
                name_to_ids.setdefault(local_name, set()).add(project_id)

        resolved: list[str] = []
        for name in names:
            if (type(name) is not str or not name or name != name.strip()
                    or any(ord(char) < 32 or ord(char) == 127 for char in name)
                    or not _semantic_project_name_occurs_once(user_text, name)):
                return None
            matches = name_to_ids.get(name, set())
            if len(matches) != 1:
                return None
            project_id = next(iter(matches))
            # A shorter candidate is not sufficient when the user's text contains
            # a longer exact name/ID belonging to another trusted project.
            if any(
                other_name != name and name in other_name
                and _semantic_project_name_occurs_once(user_text, other_name)
                and any(other_id != project_id for other_id in other_ids)
                for other_name, other_ids in name_to_ids.items()
            ):
                return None
            if project_id in resolved:
                return None
            resolved.append(project_id)
        return resolved
    except Exception:
        return None


def _explicit_project_overview_selection(user_text: str) -> str | None:
    """Recognize a narrow whole-message request; validate its IDs separately."""
    if not isinstance(user_text, str):
        return None
    text = user_text.strip()
    if any(mark in text for mark in ('"', "'", "`", "“", "”", "‘", "’", "「", "」", "『", "』", ">", "\n", "\r")):
        return None
    matched = re.fullmatch(
        r"(?:请查看|帮我查看|请帮我查看|查看|请看|看看|请展示|展示)项目\s*(.*?)\s*的工作概况[。！？!?]?",
        text,
    )
    return matched.group(1) if matched else None



def _explicit_current_batch_project_overview(user_text: str) -> str | None:
    """Recognize an exact project-id query scoped to this current Session's trusted batch."""
    if not isinstance(user_text, str) or not user_text.strip() or len(user_text) > 220:
        return None
    from turn_intent import classify_turn

    if classify_turn(user_text) == "execute":
        return None
    text = user_text.strip()
    if any(mark in text for mark in ('"', "'", "`", "“", "”", "‘", "’", "「", "」", "『", "』", ">", "\n", "\r")):
        return None
    if re.search(r"之前|以前|过去|历史|上次|以往|旧项目|工作记录|回查|检索|找回|\brecord(?:ed)?\b|\bhistory\b", text):
        return None
    normalized = re.sub(r"[\s，。！？、；：,.!?;:（）()【】\[\]{}]+", " ", text).strip()
    match = re.fullmatch(
        r"(?:(?:请给我|给我|请帮我查看|帮我查看|请查看|查看|请看|看看|看一下|请|帮我)\s*)?"
        r"项目\s*([a-z][a-z0-9-]{0,63})\s*(?:(?:现在|目前)\s*)?(?:的\s*)?"
        r"(?:工作\s*)?(?:情况如何|情况怎么样|工作概况|工作总览|工作情况)(?:吗|呢|吧|一下)?",
        normalized,
    )
    if not match:
        return None
    project_id = match.group(1)
    if re.fullmatch(r"[a-z][a-z0-9-]{0,63}", project_id) is None:
        return None
    return project_id

def _is_explicit_current_project_overview(user_text: str) -> bool:
    """Recognize only an affirmative, standalone overview request for this project."""
    if not isinstance(user_text, str) or not user_text.strip():
        return False
    from turn_intent import classify_turn

    if classify_turn(user_text) == "execute":
        return False
    text = user_text.strip().casefold()
    if any(mark in text for mark in ('"', "'", "`", "“", "”", "‘", "’", "「", "」", "『", "』", ">")):
        return False
    normalized = re.sub(r"[\s，。！？、；：,.!?;:（）()【】\[\]{}]+", "", text)
    if any(token in normalized for token in ("不要", "别", "不需要", "不用", "无需", "不必", "请勿", "禁止", "不想")):
        return False
    return re.fullmatch(
        r"(?:请给我|给我|请帮我查看|请查看|帮我查看|查看|请看|看看|看一下|请|帮我)?"
        r"(?:当前项目|本项目)(?:的)?(?:工作)?(?:情况如何|情况怎么样|工作概况|工作总览|工作情况)"
        r"(?:吗|呢|吧|一下)?", normalized,
    ) is not None

def _is_explicit_current_work_overview(user_text: str) -> bool:
    """Recognize only a standalone, affirmative request for this Session's overview."""
    if not isinstance(user_text, str) or not user_text.strip():
        return False
    from turn_intent import classify_turn

    if classify_turn(user_text) == "execute":
        return False

    text = user_text.strip().casefold()
    if re.match(r"(?m)^\s*>", text):
        return False
    # Mentions inside quoted text are not an instruction to render the overview.
    if any(mark in text for mark in ('"', "'", "`", "\u201c", "\u201d", "\u2018", "\u2019", "\u300c", "\u300d", "\u300e", "\u300f")):
        return False

    normalized = re.sub(r"[\s，。！？、；：,.!?;:（）()【】\[\]{}]+", "", text)
    if any(token in normalized for token in (
        "\u4e0d\u8981", "\u522b", "\u4e0d\u9700\u8981", "\u4e0d\u7528",
        "\u65e0\u9700", "\u4e0d\u5fc5", "\u8bf7\u52ff", "\u7981\u6b62", "\u4e0d\u60f3",
    )):
        return False
    # A current-session overview cannot answer a request for other projects or sessions.
    if any(token in normalized for token in (
        "\u5168\u9879\u76ee", "\u6574\u4e2a\u9879\u76ee", "\u6240\u6709\u9879\u76ee",
        "\u5168\u90e8\u9879\u76ee", "\u8de8\u9879\u76ee", "\u591a\u9879\u76ee", "\u5176\u4ed6\u9879\u76ee",
        "\u5168\u5de5\u7a0b", "\u6240\u6709\u5de5\u7a0b", "\u5168\u5c40", "\u5168\u5de5\u4f5c\u533a",
        "\u6240\u6709\u5de5\u4f5c\u533a", "\u5168\u90e8\u5de5\u4f5c\u533a",
        "\u8de8\u4f1a\u8bdd", "\u6240\u6709\u4f1a\u8bdd", "\u5168\u90e8\u4f1a\u8bdd",
        "\u5176\u4ed6\u4f1a\u8bdd", "\u8de8\u5bf9\u8bdd", "\u5176\u4ed6\u5bf9\u8bdd",
    )):
        return False

    markers = (
        "\u5f53\u524d\u5de5\u4f5c\u6574\u4f53\u6982\u51b5",
        "\u5f53\u524d\u5de5\u4f5c\u7684\u6574\u4f53\u6982\u51b5",
        "\u5f53\u524d\u5de5\u4f5c\u603b\u4f53\u6982\u51b5",
        "\u5f53\u524d\u5de5\u4f5c\u603b\u89c8",
        "\u5f53\u524d\u5de5\u4f5c\u6982\u51b5",
        "\u5f53\u524d\u7684\u5de5\u4f5c\u6982\u51b5",
        "\u76ee\u524d\u5de5\u4f5c\u6574\u4f53\u6982\u51b5",
        "\u76ee\u524d\u5de5\u4f5c\u603b\u89c8",
        "\u76ee\u524d\u5de5\u4f5c\u6982\u51b5",
        "\u76ee\u524d\u7684\u5de5\u4f5c\u6982\u51b5",
        "\u73b0\u5728\u5de5\u4f5c\u6982\u51b5",
        "\u5f53\u524d\u4f1a\u8bdd\u5de5\u4f5c\u6982\u51b5",
        "当前会话的工作概况", "当前会话工作整体概况", "当前会话的工作整体概况",
        "当前会话工作总览", "当前会话的工作总览",
        "本会话工作概况", "本会话的工作概况", "本会话工作整体概况",
        "本会话的工作整体概况", "本会话工作总览", "本会话的工作总览",
    )
    prefixes = (
        "", "\u8bf7", "\u8bf7\u7ed9\u6211", "\u7ed9\u6211", "\u9ebb\u70e6",
        "\u9ebb\u70e6\u7ed9\u6211", "\u5e2e\u6211", "\u8bf7\u5e2e\u6211",
        "\u67e5\u770b", "\u67e5\u4e00\u4e0b", "\u67e5\u4e0b", "\u67e5\u8be2",
        "\u770b\u770b", "\u770b\u4e00\u4e0b", "\u770b\u4e0b", "\u5e2e\u6211\u770b\u770b",
        "\u5e2e\u6211\u770b\u4e0b", "\u8bf7\u770b\u770b", "\u8bf7\u67e5\u770b",
        "\u5c55\u793a", "\u8bf7\u5c55\u793a", "\u5217\u51fa", "\u6c47\u603b",
        "\u603b\u7ed3", "\u6982\u62ec", "\u8bf4\u4e0b", "\u6211\u60f3\u770b",
        "\u6211\u60f3\u4e86\u89e3", "\u80fd\u5426\u67e5\u770b", "\u80fd\u4e0d\u80fd\u67e5\u770b",
        "\u80fd\u5426\u7ed9\u6211", "\u80fd\u4e0d\u80fd\u7ed9\u6211",
    )
    suffixes = ("", "\u5427", "\u5417", "\u5462", "\u4e00\u4e0b", "\u4e0b", "\u5373\u53ef", "\u5c31\u884c")
    return any(normalized == prefix + marker + suffix
               for prefix in prefixes for marker in markers for suffix in suffixes)
