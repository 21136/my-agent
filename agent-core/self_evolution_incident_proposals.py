"""Turn repeated, privacy-safe incident evidence into pending evolve proposals.

This module is intentionally an adapter: it never repairs or writes source code.
It records a proposal through the existing EVOLVE proposal store, whose normal
review/accept flow remains the only adoption path.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import re
import threading
import json
from file_guard import atomic_write_text

from incident_repair import IncidentEvidence, IncidentStore, canonical_id
from paths import AgentPaths

_MIN_OCCURRENCES = 2
_MAX_INCIDENTS = 5000
_LOCK = threading.Lock()


@dataclass(frozen=True)
class IncidentCluster:
    fingerprint: str
    kind: str
    effect: str
    stage: str
    tool: str
    count: int
    first_seen: str
    last_seen: str
    representative_incident_id: str
    stack: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ProposalGenerationResult:
    status: str  # created | duplicate | insufficient | blocked
    fingerprint: str
    proposal_id: str | None = None
    path: str | None = None
    count: int = 0
    reason: str = ""


def _stack_key(evidence: IncidentEvidence) -> tuple[tuple[str, str], ...]:
    # Ignore line numbers so line shifts do not split one recurring defect.
    return tuple(
        (str(frame[0]), str(frame[1]))
        for frame in evidence.stack[-6:]
        if isinstance(frame, list)
        and len(frame) == 3
        and isinstance(frame[0], str)
        and isinstance(frame[1], str)
        and re.fullmatch(r"agent-core/(?:[\w-]+/)*[\w-]+\.py", frame[0])
        and frame[1].isidentifier()
    )


def _fingerprint(evidence: IncidentEvidence) -> str:
    identity = "\n".join(
        (
            evidence.kind,
            evidence.effect,
            evidence.stage,
            evidence.tool,
            *(f"{path}:{function}" for path, function in _stack_key(evidence)),
        )
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def aggregate_incidents(
    store: IncidentStore, *, since: datetime | None = None, limit: int = _MAX_INCIDENTS
) -> tuple[IncidentCluster, ...]:
    """Aggregate validated incident records by failure identity (not raw errors)."""
    if not 1 <= limit <= _MAX_INCIDENTS:
        raise ValueError(f"limit must be between 1 and {_MAX_INCIDENTS}")
    try:
        entries = sorted(store.directory.glob("*.json"), key=lambda p: p.name)[-limit:]
    except OSError:
        return ()
    grouped: dict[str, list[IncidentEvidence]] = {}
    for path in entries:
        incident_id = path.stem
        if not canonical_id(incident_id):
            continue
        evidence = store.load(incident_id)
        if evidence is None:
            continue
        if since is not None:
            try:
                stamp = datetime.fromisoformat(evidence.reported_at)
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=UTC)
                if stamp < since:
                    continue
            except (TypeError, ValueError):
                continue
        grouped.setdefault(_fingerprint(evidence), []).append(evidence)
    clusters: list[IncidentCluster] = []
    for fingerprint, records in grouped.items():
        records.sort(key=lambda item: item.reported_at)
        representative = records[-1]
        clusters.append(
            IncidentCluster(
                fingerprint=fingerprint,
                kind=representative.kind,
                effect=representative.effect,
                stage=representative.stage,
                tool=representative.tool,
                count=len(records),
                first_seen=records[0].reported_at,
                last_seen=records[-1].reported_at,
                representative_incident_id=representative.incident_id,
                stack=_stack_key(representative),
            )
        )
    return tuple(sorted(clusters, key=lambda item: (-item.count, item.fingerprint)))


def _proposal_markdown(cluster: IncidentCluster) -> str:

    def safe_label(value: str) -> str:
        match = re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", value)
        return match.group(0) if match else "unknown"

    kind = safe_label(cluster.kind)
    stage = safe_label(cluster.stage)
    tool = safe_label(cluster.tool)
    location = (
        ", ".join(f"`{path}:{function}`" for path, function in cluster.stack)
        or "未记录到安全源码锚点"
    )
    return (
        "## 目标\n"
        f"针对固定故障类别 `{kind}`（阶段 `{stage}`，工具 `{tool}`）的重复失败，"
        "在实验区定位根因并添加回归覆盖。\n\n"
        "## 验收\n"
        "- 复现与修复验证均限定在实验区；不重放原始用户操作。\n"
        "- 保留现有权限、路径边界、确认和失败恢复机制。\n"
        "- 增加定向测试，并确认相同失败不再重复触发。\n\n"
        f"## 安全源码锚点\n{location}\n"
    )


def generate_incident_proposals(
    paths: AgentPaths, store: IncidentStore, *, conversation_id: str = "incident-auto"
) -> tuple[ProposalGenerationResult, ...]:
    """Create at most one pending proposal for each repeated incident cluster.

    The operation is idempotent with EVOLVE evidence-fingerprint deduplication.
    It does not accept proposals or change source files.
    """
    clusters = aggregate_incidents(store, since=datetime.now(UTC) - timedelta(days=30))
    return _propose(paths, clusters, conversation_id)


def _propose(paths, clusters, conversation_id):
    from evolve import (
        EvidenceItem,
        ProposalDraft,
        _build_target,
        _next_seq,
        collect_accepted_evidence_fingerprints,
        content_fingerprint,
        evaluate_dedup_gate,
        evidence_fingerprint,
        registered_topic_ids,
        write_proposal,
    )

    if (
        paths._fixed_code_root is not None
        or paths._managed_readonly_context is not None
    ):
        return ()
    repeated = [cluster for cluster in clusters if cluster.count >= _MIN_OCCURRENCES]
    if not repeated:
        return tuple(
            ProposalGenerationResult(
                "insufficient",
                c.fingerprint,
                count=c.count,
                reason="needs at least two matching incidents",
            )
            for c in clusters
        )
    if not _LOCK.acquire(blocking=False):
        return tuple(
            ProposalGenerationResult(
                "blocked",
                c.fingerprint,
                count=c.count,
                reason="proposal generation already running",
            )
            for c in repeated
        )
    try:
        topics = sorted(registered_topic_ids(paths))
        if not topics:
            return tuple(
                ProposalGenerationResult(
                    "blocked",
                    c.fingerprint,
                    count=c.count,
                    reason="no registered evolve topic",
                )
                for c in repeated
            )
        topic = "workflow" if "workflow" in topics else topics[0]
        evolve_dir = paths.evolve
        date_prefix = datetime.now(UTC).strftime("%Y%m%d")
        seq = _next_seq(evolve_dir, date_prefix)
        results: list[ProposalGenerationResult] = []
        for cluster in repeated:
            evidence_text = (
                f"重复故障签名 {cluster.fingerprint}：{cluster.kind}/{cluster.effect}，"
                f"阶段 {cluster.stage}，工具 {cluster.tool}。"
            )
            ev = EvidenceItem(
                role="system",
                quote=evidence_text,
                ref=f"incidents/{cluster.representative_incident_id}.json",
            )
            fp = evidence_fingerprint(ev.quote)
            slug = cluster.fingerprint
            draft = ProposalDraft(
                proposal_id=f"prop-{date_prefix}-{seq:03d}",
                seq=seq,
                date_prefix=date_prefix,
                type="tool_suggestion",
                mode="create",
                topics=(topic,),
                summary=f"修复重复故障 {cluster.kind}（{cluster.count} 次）",
                proposed_markdown=_proposal_markdown(cluster),
                target=_build_target(
                    proposal_type="tool_suggestion",
                    mode="create",
                    topics=(topic,),
                    memory_id="",
                    anchor="",
                    tool_name=f"incident_{slug}",
                ),
                evidence=(ev,),
                fingerprint=content_fingerprint(f"incident:{cluster.fingerprint}"),
                evidence_fingerprints=(fp,),
                conversation_id=conversation_id,
                checkpoint_at=cluster.last_seen,
                triggered_by="compact_deposit",
                trigger_phrase="自动汇总重复故障",
            )
            existing = _existing_incident_proposal(
                evolve_dir, str(draft.target["tool_name"])
            )
            if existing is not None:
                results.append(
                    ProposalGenerationResult(
                        "duplicate",
                        cluster.fingerprint,
                        existing.proposal_id,
                        existing.path.relative_to(paths.agent_root).as_posix(),
                        cluster.count,
                        f"matching {existing.status} proposal already exists",
                    )
                )
                continue
            gate = evaluate_dedup_gate(
                draft,
                paths=paths,
                accepted_evidence_fingerprints=collect_accepted_evidence_fingerprints(
                    evolve_dir
                ),
            )
            if not gate.allow:
                results.append(
                    ProposalGenerationResult(
                        "duplicate",
                        cluster.fingerprint,
                        count=cluster.count,
                        reason=gate.reason,
                    )
                )
                continue
            target = write_proposal(draft, evolve_dir=evolve_dir)
            results.append(
                ProposalGenerationResult(
                    "created",
                    cluster.fingerprint,
                    draft.proposal_id,
                    target.relative_to(paths.agent_root).as_posix(),
                    cluster.count,
                )
            )
            seq += 1
        return tuple(results)
    finally:
        _LOCK.release()


_COUNTER_LOCK = threading.Lock()
# Only fixed internal identifiers enter durable diagnostics. No tool arguments,
# model text, command output, filenames or original exception strings.
_SIGNALS = frozenset(
    {
        "verification_failed",
        "network_error",
        "temporarily_unavailable",
        "internal_error",
        "execution_error",
        "vision_response_invalid",
    }
)
FEEDBACK_AREAS = {
    'understanding': '检查用户约束、意图理解和工作区选择是否一致',
    'prompt': '检查角色、指令优先级或上下文丢失问题',
    'memory': '检查记忆召回的相关性、时效和隔离',
    'tool': '检查工具能力、参数契约和失败恢复',
    'code': '检查可复现的运行逻辑缺陷',
    'verification': '检查完成声明是否具备独立验收证据',
    'other': '从合成用例独立验证用户反馈与交付不一致的问题',
}
_ADDITIONAL_SIGNAL_PAIRS = frozenset(
    {
        *(("feedback", name) for name in FEEDBACK_AREAS),
        ("dialogue", "user_correction"),
        ("web_search", "network_error"),
        ("fetch_url", "network_error"),
        ("run_command", "execution_error"),
        ("verify_related_changes", "verification_failed"),
        ("tool_loop", "repeated_operation"),
        ("tool_loop", "missing_capability"),
        ("tool_loop", "manual_intervention"),
        ("tool_loop", "inefficient_run"),
    }
)
_SIGNAL_GOALS = {
    **{('feedback', name): goal + '。这是模型归类的反馈，不是已证实缺陷；独立验证，证据不足时不修改'
       for name, goal in FEEDBACK_AREAS.items()},
    ("dialogue", "user_correction"): "仅检查用户纠正事件的安全处理和最小回归行为",
    ("tool_loop", "repeated_operation"): "定位重复操作循环并验证停止/去重行为",
    ("tool_loop", "missing_capability"): "定位能力缺口处理并验证明确失败与安全回退",
    ("tool_loop", "manual_intervention"): "定位人工介入边界并验证控制权与状态恢复",
    ("tool_loop", "inefficient_run"): "定位低效执行路径并验证有界、可复现的改进",
}
_TOOLS = frozenset(
    {
        "read_file",
        "list_dir",
        "grep",
        "glob_file_search",
        "codebase_search",
        "run_evolved",
        "write_text",
        "patch_file",
        "append_text",
        "vision_batch",
    }
)


def _within_rolling_window(value: str, now: datetime) -> bool:
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        stamp = stamp.astimezone(UTC)
        return now - timedelta(days=30) <= stamp <= now
    except (TypeError, ValueError, OverflowError):
        return False


def _existing_incident_proposal(evolve_dir, target: str):
    from evolve import iter_proposal_files, load_proposal_file

    for path in iter_proposal_files(evolve_dir, include_archive=True):
        try:
            record = load_proposal_file(path)
        except (OSError, ValueError):
            continue
        if record.target.get("tool_name") == target and record.status in {
            "pending", "accepted", "rejected"
        }:
            return record
    return None

def record_failure(paths, tool, code, conversation_id):
    if (
        not (code in _SIGNALS or (tool, code) in _ADDITIONAL_SIGNAL_PAIRS)
        or (tool not in _TOOLS and (tool, code) not in _ADDITIONAL_SIGNAL_PAIRS)
        or paths._fixed_code_root is not None
        or paths._managed_readonly_context is not None
    ):
        return ()
    now = datetime.now(UTC)
    key = hashlib.sha256(f"{tool}:{code}".encode()).hexdigest()[:16]
    directory = paths.data / "incidents"
    with _COUNTER_LOCK:
        directory.mkdir(exist_ok=True)
        if directory.resolve() != paths.data.resolve() / "incidents":
            return ()
        path = directory / f"failure-{key}.json"
        if path.is_symlink():
            return ()
        stamps = []
        if path.is_file() and path.stat().st_size < 8192:
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
                stamps = [
                    x
                    for x in previous
                    if isinstance(x, str)
                    and _within_rolling_window(x, now)
                ]
            except (ValueError, TypeError):
                stamps = []
        stamps = stamps[-99:] + [now.isoformat()]
        atomic_write_text(
            path, json.dumps(stamps), agent_root=paths.agent_root, backup=False
        )
    cluster = IncidentCluster(
        key,
        code,
        "unverified",
        "tool_result",
        tool,
        len(stamps),
        stamps[0],
        stamps[-1],
        f"failure-{key}",
        (),
    )
    return _propose(paths, [cluster], conversation_id)


def experiment_request(paths, text):
    """Only an explicit experiment request may start a run. Never execute proposal prose."""
    match = re.fullmatch(
        r"(?:请)?(?:在)?实验区(?:执行|处理|验证|修复)提案\s*(prop-\d{8}-\d{3,})[。！!]?",
        text.strip(),
    )
    if not match:
        return None
    from evolve import find_proposal_path, load_proposal_file

    proposal_id = match[1]
    path = find_proposal_path(paths.evolve, proposal_id)
    if not path or path.is_symlink() or path.parent != paths.evolve / "proposals":
        raise ValueError("proposal unavailable")
    record = load_proposal_file(path)
    if (
        record.proposal_id != proposal_id
        or record.status != "pending"
        or record.type != "tool_suggestion"
    ):
        raise ValueError("not a pending diagnostic proposal")
    target = record.target.get("tool_name")
    for tool, code in sorted(
        {(tool, code) for tool in _TOOLS for code in _SIGNALS}
        | set(_ADDITIONAL_SIGNAL_PAIRS)
    ):
        key = hashlib.sha256(f"{tool}:{code}".encode()).hexdigest()[:16]
        if target == f"incident_{key}":
            goal = _SIGNAL_GOALS.get(
                (tool, code), "定位固定类别的重复失败并验证回归"
            )
            return (
                f"实验区目标：处理诊断提案 {proposal_id}；信号类别为 {tool}/{code}。{goal}。\n"
                "先用合成输入复现，再做最小必要修复并运行定向回归；不重放用户操作，"
                "不扩大权限，不自动接受提案，也不合入稳定区。"
            )
    for cluster in aggregate_incidents(IncidentStore(paths.data / "incidents")):
        if cluster.count >= 2 and target == "incident_" + cluster.fingerprint:
            return (
                f"实验区目标：处理诊断提案 {proposal_id}；复现重复事件指纹对应的安全写入冲突，"
                "用合成输入验证修复并运行定向回归；不重放用户操作，不扩大权限，不合入稳定区。"
            )
    raise ValueError("unrecognized diagnostic proposal")
