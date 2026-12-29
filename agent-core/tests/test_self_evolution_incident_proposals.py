from __future__ import annotations

from datetime import UTC, datetime
import json

from incident_repair import IncidentStore
from paths import AgentPaths
from self_evolution_support.self_evolution_incident_proposals import (
    aggregate_incidents,
    generate_incident_proposals,
)


def _record(store, *, stack, stamp):
    evidence = store.record(RuntimeError("hidden"), request_id=None, version=None)
    evidence = evidence.__class__(
        incident_id=evidence.incident_id,
        kind=evidence.kind,
        effect=evidence.effect,
        stage=evidence.stage,
        tool=evidence.tool,
        request_id=None,
        version=None,
        reported_at=stamp,
        stack=stack,
    )
    (store.directory / f"{evidence.incident_id}.json").write_text(
        json.dumps(evidence.__dict__, ensure_ascii=False), encoding="utf-8"
    )
    return evidence


def test_aggregate_incidents_ignores_line_numbers_and_invalid_records(tmp_path):
    store = IncidentStore(tmp_path)
    now = datetime.now(UTC).isoformat()
    _record(store, stack=[["agent-core/foo.py", "run", 10]], stamp=now)
    _record(store, stack=[["agent-core/foo.py", "run", 99]], stamp=now)
    (tmp_path / "bad.json").write_text("{}", encoding="utf-8")
    groups = aggregate_incidents(store)
    assert len(groups) == 1 and groups[0].count == 2


def test_generate_is_pending_and_idempotent(tmp_path):
    (tmp_path / "evolve").mkdir(parents=True)
    (tmp_path / "evolve/_index.core.toml").write_text(
        '[[topic]]\nid = "workflow"\nname="workflow"\ndescription="workflow"\nprompt="workflow.md"\n',
        encoding="utf-8",
    )
    paths = AgentPaths.from_root(tmp_path)
    paths.data.mkdir(exist_ok=True)
    store = IncidentStore(paths.data / "incidents")
    now = datetime.now(UTC).isoformat()
    _record(store, stack=[["agent-core/foo.py", "run", 10]], stamp=now)
    _record(store, stack=[["agent-core/foo.py", "run", 11]], stamp=now)
    first = generate_incident_proposals(paths, store)
    assert first[0].status == "created"
    assert (paths.agent_root / first[0].path).is_file()
    second = generate_incident_proposals(paths, store)
    assert second[0].status == "duplicate"
    assert len(list((paths.evolve / "proposals").glob("*.md"))) == 1


def test_single_incident_does_not_create_proposal(tmp_path):
    (tmp_path / "evolve").mkdir(parents=True)
    (tmp_path / "evolve/_index.core.toml").write_text(
        '[[topic]]\nid = "workflow"\nname="workflow"\ndescription="workflow"\nprompt="workflow.md"\n',
        encoding="utf-8",
    )
    paths = AgentPaths.from_root(tmp_path)
    paths.data.mkdir(exist_ok=True)
    store = IncidentStore(paths.data / "incidents")
    _record(
        store,
        stack=[["agent-core/foo.py", "run", 10]],
        stamp=datetime.now(UTC).isoformat(),
    )
    result = generate_incident_proposals(paths, store)
    assert result[0].status == "insufficient"


def test_tool_failure_filter_and_pending_dedup(tmp_path):
    from self_evolution_support.self_evolution_incident_proposals import record_failure

    (tmp_path / "evolve").mkdir(parents=True)
    (tmp_path / "evolve/_index.core.toml").write_text(
        '[[topic]]\nid="workflow"\nname="a"\ndescription="b"\nprompt="workflow.md"\n',
        encoding="utf-8",
    )
    paths = AgentPaths.from_root(tmp_path)
    paths.data.mkdir(exist_ok=True)
    assert not record_failure(paths, "read_file", "permission_denied", "a")
    assert not record_failure(paths, "user supplied filename", "execution_error", "a")
    assert not (paths.data / "incidents").exists()
    for status in ("insufficient", "created", "duplicate"):
        rows = record_failure(paths, "run_evolved", "verification_failed", "a")
        assert rows[0].status == status
    assert len(list((paths.evolve / "proposals").glob("*.md"))) == 1
    from self_evolution_support.self_evolution_incident_proposals import experiment_request

    assert experiment_request(paths, "查看提案 " + rows[0].proposal_id) is None
    task = experiment_request(paths, "实验区处理提案 " + rows[0].proposal_id)
    assert "verification_failed" in task and "不自动接受" in task


def _paths_with_workflow(tmp_path):
    (tmp_path / "evolve").mkdir(parents=True)
    (tmp_path / "evolve/_index.core.toml").write_text(
        '[[topic]]\nid="workflow"\nname="a"\ndescription="b"\nprompt="workflow.md"\n',
        encoding="utf-8",
    )
    paths = AgentPaths.from_root(tmp_path)
    paths.data.mkdir(exist_ok=True)
    return paths


def test_additional_fixed_signal_pairs_create_safe_experiment_targets(tmp_path):
    from self_evolution_support.self_evolution_incident_proposals import experiment_request, record_failure

    paths = _paths_with_workflow(tmp_path)
    pairs = (
        ("web_search", "network_error"),
        ("fetch_url", "network_error"),
        ("run_command", "execution_error"),
        ("verify_related_changes", "verification_failed"),
        ("dialogue", "user_correction"),
        ("tool_loop", "repeated_operation"),
        ("tool_loop", "missing_capability"),
        ("tool_loop", "manual_intervention"),
        ("tool_loop", "inefficient_run"),
    )
    for tool, code in pairs:
        first = record_failure(paths, tool, code, "a")
        assert first[0].status == "insufficient"
        rows = record_failure(paths, tool, code, "a")
        assert rows[0].status == "created"
        task = experiment_request(paths, f"实验区处理提案 {rows[0].proposal_id}")
        assert task and tool in task and code in task
        assert "不重放用户操作" in task
        assert "\\n" not in task

    assert not record_failure(paths, "dialogue", "repeated_operation", "a")
    assert not record_failure(paths, "tool_loop", "user_correction", "a")
    assert not record_failure(paths, "arbitrary_tool", "user_correction", "a")


def test_failure_counts_use_only_the_rolling_30_day_window(tmp_path):
    from datetime import timedelta
    import hashlib
    from self_evolution_support.self_evolution_incident_proposals import record_failure

    paths = _paths_with_workflow(tmp_path)
    tool, code = "run_evolved", "verification_failed"
    key = hashlib.sha256(f"{tool}:{code}".encode()).hexdigest()[:16]
    incidents = paths.data / "incidents"
    incidents.mkdir()
    (incidents / f"failure-{key}.json").write_text(
        json.dumps([(datetime.now(UTC) - timedelta(days=31)).isoformat()]),
        encoding="utf-8",
    )
    result = record_failure(paths, tool, code, "a")
    assert result[0].status == "insufficient"
    stamps = json.loads((incidents / f"failure-{key}.json").read_text(encoding="utf-8"))
    assert len(stamps) == 1


def test_rejected_and_accepted_incident_proposals_are_not_recreated(tmp_path):

    from evolve import accept_proposal, reject_proposal
    from self_evolution_support.self_evolution_incident_proposals import record_failure

    for disposition in ("rejected", "accepted"):
        case = tmp_path / disposition
        paths = _paths_with_workflow(case)
        tool, code = "run_evolved", "verification_failed"
        record_failure(paths, tool, code, "a")
        created = record_failure(paths, tool, code, "a")[0]
        if disposition == "rejected":
            reject_proposal(created.proposal_id, paths=paths)
        else:
            accept_proposal(created.proposal_id, paths=paths)
        result = record_failure(paths, tool, code, "a")
        assert result[0].status == "duplicate"
        assert result[0].proposal_id == created.proposal_id
        proposal_files = list((paths.evolve / "proposals").glob("*.md"))
        proposal_files += list((paths.evolve / "proposals/archive").glob("*.md"))
        assert len(proposal_files) == 1
