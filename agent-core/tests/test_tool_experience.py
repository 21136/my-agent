from __future__ import annotations

import sys
from pathlib import Path

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from session import create_new
from tests.isolation_helpers import temporary_agent_paths
from tool_experience import hint, record


def _session(paths, conversation_id: str, project_id: str):
    session = create_new(paths, conversation_id=conversation_id)
    session.meta.project_id = project_id
    session.save()
    return session


def _failed(tool_name: str):
    return [[tool_name, False, 1]]


def _succeeded(tool_name: str):
    return [[tool_name, True, 1]]


def test_two_failed_rounds_offer_hint_only_for_the_failed_tool():
    with temporary_agent_paths() as paths:
        session = _session(paths, "tool-exp-failure", "project-alpha")

        record(session, _failed("write_text"), "failed")
        assert not hint(session, "write_text")
        record(session, _failed("write_text"), "settled")

        prompt = hint(session, "write_text")
        assert isinstance(prompt, str) and prompt.strip()
        assert not hint(session, "web_search")


def test_failure_then_success_in_one_round_is_not_a_failed_round_and_two_successes_clear_hint():
    with temporary_agent_paths() as paths:
        session = _session(paths, "tool-exp-rounds", "project-alpha")

        record(session, _failed("patch_file"), "failed")
        record(session, [["patch_file", False, 1], ["patch_file", True, 1]], "settled")
        assert not hint(session, "patch_file")

        record(session, _failed("patch_file"), "failed")
        assert hint(session, "patch_file")
        record(session, _succeeded("patch_file"), "settled")
        assert hint(session, "patch_file")
        record(session, _succeeded("patch_file"), "settled")
        assert not hint(session, "patch_file")


def test_experience_is_project_scoped_and_cancelled_round_does_not_count():
    with temporary_agent_paths() as paths:
        alpha = _session(paths, "tool-exp-alpha", "project-alpha")
        beta = _session(paths, "tool-exp-beta", "project-beta")

        record(alpha, _failed("run_command"), "failed")
        record(beta, _failed("run_command"), "failed")
        assert not hint(alpha, "run_command")
        assert not hint(beta, "run_command")

        record(alpha, _failed("run_command"), "cancelled")
        assert not hint(alpha, "run_command")
        record(alpha, _failed("run_command"), "failed")
        assert hint(alpha, "run_command")
        assert not hint(beta, "run_command")


def test_experience_recovery_evidence_is_bounded_and_non_mutating():
    from tool_experience import annotate
    from experiment_learning import TurnObservation
    from types import SimpleNamespace
    with temporary_agent_paths() as paths:
        s = create_new(paths)
        obs = TurnObservation()
        for name, code in [('read_file','permission_denied'),('read_file','not_found'),('list_dir',''),('read_file','')]:
            obs.tool(name, {'path':'private.txt'}, SimpleNamespace(ok=not code,error=SimpleNamespace(code=code)))
        assert len(obs.experience)==3
        for _ in range(2):
            record(s,obs.experience,'settled')
        for _ in range(2):
            record(s,obs.experience[:1],'failed')
        tools = [{'function':{'name':'read_file','description':'read'}}]
        result = annotate(s,tools)
        prompt = result[0]['function']['description']
        assert '父目录' in prompt and 'list_dir' in prompt and '因果' in prompt
        assert len(result)==1 and tools[0]['function']['description']=='read'
        assert 'private.txt' not in (paths.data/'tool-experience.json').read_text()
        for _ in range(2):
            record(s,[['read_file',True,1]],'settled')
        record(s,obs.experience[:1],'failed')
        assert not hint(s,'read_file')
