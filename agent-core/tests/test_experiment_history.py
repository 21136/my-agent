import sqlite3
from types import SimpleNamespace

import pytest

from experiment_history import History


@pytest.fixture
def paths(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    return SimpleNamespace(data=data)


def test_remember_recall_and_persist(paths):
    history = History(paths)
    history.remember("build", "missing dependency", "failed", {"tests": 2, "fixed": False}, ["a" * 40])
    history.remember("build", "updated import", "passed", {"tests": 4, "fixed": True}, ["b" * 40])
    recalled = History(paths).recall("build")
    assert recalled["failed_hashes"] == ["a" * 40]
    assert [row["outcome"] for row in recalled["recent"]] == ["passed", "failed"]
    assert recalled["recent"][0]["comparison"] == {"fixed": True, "tests": 4}


def test_priority_decreases_with_frequency_and_failure(paths):
    history = History(paths)
    initial = history.priority("task")
    history.remember("task", "ok", "passed", None, ["1" * 40])
    after_success = history.priority("task")
    history.remember("task", "broken", "failed", None, ["2" * 40])
    after_failure = history.priority("task")
    assert initial > after_success > after_failure
    assert history.priority("unseen") == initial


@pytest.mark.parametrize("args", [
    (None, "d", "passed", None, []),
    ("k", None, "passed", None, []),
    ("k", "d", "passed", [], []),
    ("k", "d", "passed", None, ()),
    ("k", "d", "passed", None, ["not-a-hash"]),
])
def test_rejects_invalid_input(paths, args):
    with pytest.raises((TypeError, ValueError)):
        History(paths).remember(*args)


def test_bounds_payload_and_history(paths):
    history = History(paths)
    with pytest.raises(ValueError):
        history.remember("k", "d", "passed", {"large": "x" * 5000}, [])
    for index in range(25):
        history.remember("k", f"diagnosis {index}", "failed", None, [f"{index + 1:040x}"])
    recalled = history.recall("k")
    assert len(recalled["recent"]) == 5
    assert recalled["recent"][0]["diagnosis"] == "diagnosis 24"
    with sqlite3.connect(history.path) as db:
        assert db.execute("SELECT count(*) FROM experiment_history WHERE key='k'").fetchone()[0] == 20


def test_key_isolation(paths):
    history = History(paths)
    history.remember("alpha", "problem", "failed", None, ["a" * 40])
    assert history.recall("beta") == {"failed_hashes": [], "recent": []}


def test_history_releases_database_after_each_request(paths):
    history = History(paths)
    history.remember('task','diagnosis','failed',{},[])
    history.priority('task')
    history.recall('task')
    history.path.rename(paths.data / 'closed.sqlite3')
