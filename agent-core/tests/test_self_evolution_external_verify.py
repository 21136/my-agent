import io
import tarfile

import pytest

import self_evolution_external_verify as handoff
from self_evolution_auto_runner import Verification


IMAGE = "sha256:" + "a" * 64


def tar_contents(archive):
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as files:
        return {member.name: files.extractfile(member).read() for member in files}


def test_fixed_compile_only_and_payload_paths_do_not_come_from_candidate(monkeypatch):
    runs = []

    class Runner:
        def __init__(self, image, tests, **policy):
            assert image == IMAGE
            self.tests = tests
            self.policy = policy

        def run(self, archive, *, cancelled):
            runs.append((self.tests, self.policy, tar_contents(archive), cancelled))
            return Verification(True, "passed")

    monkeypatch.setattr(handoff, "DockerVerifier", Runner)
    old = b"x = 1\r\n"
    updated = b"raise AssertionError('candidate must not be executed')\r\n"
    new_test = b"raise RuntimeError('candidate tests must not be collected')\n"
    cancelled = lambda: False
    result = handoff.verify_external_projection(
        IMAGE,
        {"agent-core/server.py": old},
        {"agent-core/server.py": updated, "agent-core/tests/test_new.py": new_test},
        cancelled=cancelled,
    )
    assert result.passed
    assert len(runs) == 2
    for (tests, policy, members, callback), expected in zip(runs, [(old,), (updated, new_test)]):
        assert tests == ("agent-core/tests/test_host_handoff_compile.py",)
        assert tuple(members) == policy["allowed_paths"]
        assert callback is cancelled
        assert policy["minimum_passes"] == 1
        assert all(name.startswith("agent-core/_handoff_payload/") for name in tuple(members)[1:])
        guard, *payloads = members.values()
        assert b"compile(" in guard
        assert b"exec(" not in guard
        assert tuple(payloads) == expected


def test_baseline_failure_is_fail_closed(monkeypatch):
    attempts = []

    class Runner:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, archive, *, cancelled):
            attempts.append(archive)
            return Verification(False, "Docker unavailable", 1)

    monkeypatch.setattr(handoff, "DockerVerifier", Runner)
    result = handoff.verify_external_projection(
        IMAGE, {"agent-core/a.py": b"x=1"}, {"agent-core/a.py": b"x=2"},
        cancelled=lambda: False,
    )
    assert not result.passed
    assert "Docker unavailable" in result.summary
    assert len(attempts) == 1


@pytest.mark.parametrize("image,baseline,projected,cancelled", [
    ("mutable:latest", {}, {"agent-core/good.py": b"ok=1"}, False),
    (IMAGE, {}, {}, False),
    (IMAGE, {"agent-core/a.py": b"x=1"}, {"agent-core/b.py": b"x=2"}, False),
    (IMAGE, {}, {"agent-core/a.py": b"x=1"}, True),
])
def test_invalid_or_cancelled_input_is_not_checked(monkeypatch, image, baseline, projected, cancelled):
    def unexpected(*args, **kwargs):
        raise AssertionError("Docker should not be started")

    monkeypatch.setattr(handoff, "DockerVerifier", unexpected)
    assert not handoff.verify_external_projection(
        image, baseline, projected, cancelled=lambda: cancelled,
    ).passed
