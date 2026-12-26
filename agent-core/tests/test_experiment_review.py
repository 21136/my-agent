from experiment_review import Review
from paths import AgentPaths
from tests.test_self_evolution_experiment import make_service
from self_evolution_auto import AutoResult


def setup_paths(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "evolve").mkdir()
    (tmp_path / "evolve/_index.core.toml").touch()
    return AgentPaths.from_root(tmp_path)


def test_diagnosis_without_evidence_stops_and_is_recalled(tmp_path):
    paths = setup_paths(tmp_path)
    auto, repo, verifier = make_service(
        tmp_path, [], [{"diagnosis": "insufficient evidence", "cases": []}]
    )
    review = Review(paths, "prop-20261225-001", {"tools": [["custom", True, 1]]})
    result = auto.run_experiment("evaluate", review=review)
    assert result.status == "no_change" and not repo.publishes and not verifier.runs
    assert review.history.recall(review.key)["recent"]


def test_failed_patch_is_not_repeated(tmp_path):
    paths = setup_paths(tmp_path)
    key = "prop-20261225-002"
    review = Review(paths, key, {})
    review.diagnosis = "test failed"
    review.failed = set()
    assert review.fresh({"a": "bad change"})
    assert not review.fresh({"a": "bad change"})
    review.finish(AutoResult("failed", "failed"))
    new = Review(paths, key, {})
    new.failed = set(new.history.recall(key)["failed_hashes"])
    assert not new.fresh({"a": "bad change"})
    assert new.fresh({"a": "different change"})


def test_untrusted_model_cannot_return_python(tmp_path):
    paths = setup_paths(tmp_path)
    auto, repo, verifier = make_service(
        tmp_path, [], [{"diagnosis": "x", "cases": ["print(1)"]}]
    )
    result = auto.run_experiment(
        "evaluate", review=Review(paths, "prop-20261225-003", {})
    )
    assert result.status == "blocked" and not repo.publishes and not verifier.runs


def test_generated_scenario_repairs_isolated_fixture(tmp_path):
    _run_isolated_fixture(tmp_path, protected=False)


def test_generated_scenario_cannot_edit_host_stop_logic(tmp_path):
    _run_isolated_fixture(tmp_path, protected=True)


def _run_isolated_fixture(tmp_path, protected):
    import json, io, tarfile
    from self_evolution_auto import AutoEvolution, AutoPolicy
    from self_evolution_auto_runner import Verification

    paths = setup_paths(tmp_path)
    module = 'execution_lifecycle' if protected else 'tool_display'
    name = f'agent-core/{module}.py'
    test = f'agent-core/tests/test_{module}.py'
    policy = AutoPolicy(
        tmp_path,
        tmp_path,
        "test",
        "sha256:" + "1" * 64,
        (name,),
        (name, test),
        (test,),
        1,
        10,
    )
    scripts = []

    class Repo:
        def head(self):
            return "base"

        def source(self, *args):
            return {name: 'state = "broken"'}

        def prepare(self, base, changes):
            assert changes == {name: 'state = "running"'}
            return "candidate"

        def archive(self, tree, files):
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode="w") as tar:
                for path in files:
                    info = tarfile.TarInfo(path)
                    info.size = len(tree)
                    tar.addfile(info, io.BytesIO(tree.encode()))
            return output.getvalue()

        def publish(self, *args):
            return "a" * 40

    class Verifier:
        def preflight(self):
            pass

        def run(self, archive, *, cancelled):
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                scripts.append(
                    tar.extractfile(
                        "agent-core/tests/test_generated_experiment.py"
                    ).read()
                )
                passed = tar.extractfile(name).read() == b"candidate"
            return Verification(
                passed,
                "",
                int(not passed),
                {
                    "tests/test_generated_experiment.py::case": "passed"
                    if passed
                    else "failed",
                    "fixed": "passed",
                },
                True,
            )

    cases = [
        {
            "name": "running",
            "steps": [
                {
                    "call": "start_or_activate",
                    "args": {"mode": "agent"},
                    "assert": {"state": "running"},
                }
            ],
        }
    ]
    if not protected:
        cases = [dict(name='display',call='display_tool_name',args={'tool':'read_file'},expected='读取文件')]
    answers = iter(
        [
            {"diagnosis": "wrong initial state", "cases": cases},
            {"valid": True},
            {
                "action": "edit",
                "message": "fix state",
                "edits": [{"path": name, "before": "broken", "after": "running"}],
            },
            {"decision": "accept", "reason": "ok"},
        ]
    )
    auto = AutoEvolution(
        policy,
        lambda *_: json.dumps(next(answers)),
        open_repo=lambda _: Repo(),
        make_verifier=lambda _: Verifier(),
    )
    review = Review(paths, "prop-20261225-004", {})
    result = auto.run_experiment("repair state", review=review)
    if protected:
        assert result.status == 'failed' and 'host-owned' in result.detail and not result.commit
        return
    assert result.status == "published", result
    assert scripts[0] == scripts[1] and result.comparison["candidate_passed"] == 2
    assert review.history.recall(review.key)["recent"]


def test_multiple_modules_select_only_authorized_source(tmp_path):
    from types import SimpleNamespace
    import pytest
    paths = setup_paths(tmp_path)
    source = {'agent-core/tool_display.py':'display', 'agent-core/execution_lifecycle.py':'other'}
    review = Review(paths,'test',{})
    auto = SimpleNamespace(_ask=lambda *_: {'module':'server'})
    with pytest.raises(ValueError):
        review.plan(auto,source,'goal',lambda: False)
    seen=[]
    def reply(prompt,data,cancelled):
        seen.append(data)
        if len(seen)==1:
            return {'module':'tool_display'}
        return {'diagnosis':'no related issue','cases':[]}
    auto._ask=reply
    assert review.plan(auto,source,'goal',lambda:False) is None
    assert 'source' not in seen[0]
    assert seen[1]['source']=={'agent-core/tool_display.py':'display'}
    assert review.path=='agent-core/tool_display.py'
