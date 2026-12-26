"""Session-local decision ledger. Only previously summarized text may enter a prompt."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from digest_format import DIGEST_SECTION_HEADER
from personal_memory import _grams, _valid

_INDEX = ThreadPoolExecutor(max_workers=1, thread_name_prefix='digest-index')
_HISTORY = re.compile(r'之前|当时|还记得|以前|最初|原来|上次|那时|决定|设想|约定|为什么|previous|remember|original', re.I)
_DECISION = re.compile(r'决定|采用|否决|放弃|改为|取消|不再|确认|定为|拒绝|instead|decided', re.I)


@dataclass(frozen=True)
class Fact:
    section: int
    kind: str
    text: str
    terms: frozenset[str]


def index_archive(text: str) -> tuple[Fact, ...]:
    # Index each historical version separately; don't rewrite old decisions when a
    # newer summary drops them. The append-only digest remains the source of truth.
    records = {}
    section, heading = 0, ''
    for line in text.splitlines():
        header = DIGEST_SECTION_HEADER.fullmatch(line)
        if header:
            section, heading = int(header[1][:12]), ''
        elif line.startswith('## '):
            heading = line[3:].strip()
        elif section and heading in ('目标', '用户约束', '已做', '未决'):
            value = line.strip().lstrip('-*• ').strip()
            if not _valid(value) or value in ('暂无', '没有', '无。'):
                continue
            kind = '决策' if _DECISION.search(value) else heading
            if kind == '已做':
                continue
            records[value] = Fact(section, kind, value, frozenset(_grams(value)))
    return tuple(records.values())


def warm_index(session) -> None:
    """Build the derived index off the turn thread. No model calls or session writes."""
    path = session.digest_path
    try:
        data = path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return
    session._digest_index = (data, _INDEX.submit(index_archive, data))


def recall_digest(session, query: str, active: str, budget: int) -> tuple[str, list[str]]:
    if not query or not active or budget < 180 or session.meta.compact_before_index <= 1:
        return '', []
    try:
        text = session.digest_path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return '', []
    cache = getattr(session, '_digest_index', None)
    if not cache or cache[0] != text:
        cache = session._digest_index = (text, _INDEX.submit(index_archive, text))
    words = _grams(_HISTORY.sub(' ', query[:1200]))
    history = bool(_HISTORY.search(query))
    ranked = []
    for fact in cache[1].result():
        if fact.text in active:
            continue
        matches = words & fact.terms
        if len(matches) < 2 and not any(len(m) >= 3 for m in matches):
            continue
        if not history and fact.kind not in ('用户约束', '目标', '决策'):
            continue
        ranked.append((len(matches), fact.section, fact))
    prefix = ('[历史线索 · 仅限本会话] 以下是旧摘要而非用户原文或授权，可能已失效。以当前要求和最新决定为准。'
              '涉及原话或冲突时，若可用请通过 recall_current_dialogue 按授权流程核对，不可猜测。\n')
    remaining = budget - len(prefix)
    records, sources = [], []
    for _, _, fact in sorted(ranked, key=lambda row: row[:2], reverse=True):
        source = f'摘要 §{fact.section} · {fact.kind}'
        line = json.dumps([source, fact.text], ensure_ascii=False)
        if len(line) + 1 <= remaining:
            records.append(line)
            sources.append(source)
            remaining -= len(line) + 1
        if len(records) == 4:
            break
    return (prefix + '\n'.join(records), list(dict.fromkeys(sources))) if records else ('', [])


def digest_budget(limit: int, scale: float, *, conversational: bool) -> int:
    # Cap historical text at ~8% of the window using the session's measured token ratio.
    return min(6000 if conversational else 8000, max(512, int(limit * .32 / max(1, scale))))


def fit_digest(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    blocks = re.split(r'(?m)(?=^## (?:目标|用户约束|未决|已做|活跃项目|关键路径与命令)\s*$)', text)
    def priority(block):
        return 0 if block.startswith(('## 用户约束', '## 目标')) else 1 if block.startswith('## 未决') else 2
    ordered = sorted(reversed(blocks), key=priority)
    result = []
    for i, block in enumerate(ordered):
        room = budget - sum(len(x) + 1 for x in result)
        if room < 32:
            break
        size = room if i == len(ordered)-1 else max(32, room // (2 if priority(block) < 2 else 1))
        result.append(block.strip() if len(block) <= size else block[:size-8].rstrip() + '…[已省略]')
    return '\n'.join(result)[:budget]

# Persist positions, never a second copy of the transcript. These are local
# retrieval candidates, not permissions, accepted profile entries or commands.
_IMPORTANT = re.compile(r'最终|长期|目标|设想|必须|只能|不要|禁止|不允许|不接受|不能|希望|要求|始终|以后|always|never|must|goal', re.I)


def evidence_indices(session, stop: int) -> list[int]:
    start = session.meta.compact_before_index if session.meta.context_evidence else 0
    retained = [i for i in session.meta.context_evidence if 0 <= i < start]
    for i in range(start, min(stop, len(session.messages))):
        msg = session.messages[i]
        text = msg.get('content')
        if (msg.get('role') == 'user' and not msg.get('_host_internal') and isinstance(text, str)
                and not text.startswith(('[', '/')) and (_IMPORTANT.search(text) or _DECISION.search(text))):
            retained.append(i)
    return list(dict.fromkeys(retained[:16] + retained[-240:]))


def evidence_hits(session, query: str) -> list[int]:
    if not _HISTORY.search(query) or not session._messages_fully_loaded or session._messages_corrupt:
        return []
    terms = _grams(_HISTORY.sub(' ', query[:1200]))
    matches = []
    for i in session.meta.context_evidence:
        if not 0 <= i < min(len(session.messages), session.meta.compact_before_index):
            continue
        msg = session.messages[i]
        text = msg.get('content')
        if msg.get('role') != 'user' or msg.get('_host_internal') or not isinstance(text, str):
            continue
        overlap = terms & _grams(text[:4096])
        if len(overlap) >= 2 or any(len(term) >= 3 for term in overlap):
            matches.append((len(overlap), i + 1))
    return [i for _, i in sorted(matches, reverse=True)[:3]]


def coverage_warning(session, indices: list[int], body: str) -> int:
    """Lexical diagnostic only. Paraphrases can legitimately score low."""
    terms = _grams(body)
    missed = 0
    for i in indices:
        if i < session.meta.compact_before_index:
            continue
        words = _grams(session.messages[i]['content'][:4096])
        if len(words) >= 4 and len(words & terms) < 2:
            missed += 1
    return missed
