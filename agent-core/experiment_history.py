"""Bounded local SQLite history for experiment outcomes.

Only compact diagnoses, status labels, small comparison values and patch
fingerprints are persisted; patch/source contents are never accepted.
"""
from __future__ import annotations

from contextlib import closing
import json
import math
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

_MAX_KEY_CHARS = 160
_MAX_DIAGNOSIS_CHARS = 1200
_MAX_OUTCOME_CHARS = 80
_MAX_COMPARISON_BYTES = 4096
_MAX_PATCHES = 32
_MAX_HASH_CHARS = 128
_MAX_ROWS = 1024
_MAX_PER_KEY = 20
_RECENT_COUNT = 5
_FAILING_OUTCOMES = {"failed", "failure", "error", "rejected", "regressed", "timeout", "cancelled"}
_SUCCESS_OUTCOMES = {"success", "succeeded", "passed", "fixed", "published", "complete", "completed"}
_HASH = re.compile(r"^[a-fA-F0-9]{7,128}$")
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    identity = str(path.resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(identity, threading.RLock())


def _text(value: Any, name: str, limit: int, *, nonempty: bool = True) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a string")
    if (nonempty and not value.strip()) or len(value) > limit or "\x00" in value:
        raise ValueError(f"{name} is empty or exceeds its size limit")
    return value.strip()


def _comparison(value: dict | None) -> str | None:
    if value is None:
        return None
    if type(value) is not dict:
        raise TypeError("comparison must be a dict or None")
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("comparison must contain JSON-compatible finite values") from exc
    if len(encoded.encode("utf-8")) > _MAX_COMPARISON_BYTES:
        raise ValueError("comparison exceeds its size limit")
    return encoded


def _is_failure(outcome: str) -> bool:
    status = outcome.strip().casefold().replace(" ", "_").replace("-", "_")
    if status in _SUCCESS_OUTCOMES or status.startswith(("success_", "passed_", "fixed_", "published_")):
        return False
    if status in _FAILING_OUTCOMES or any(word in status for word in ("fail", "error", "regress", "reject", "timeout")):
        return True
    return False


class History:
    """Persist bounded experiment history under ``paths.data``."""

    def __init__(self, paths: Any) -> None:
        data = Path(paths.data)
        data.mkdir(parents=True, exist_ok=True)
        self.path = data / "experiment-history.sqlite3"
        if data.is_symlink() or self.path.is_symlink():
            raise ValueError("experiment history path cannot be a symlink")
        self._lock = _lock_for(self.path)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS experiment_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL,
                diagnosis TEXT NOT NULL,
                outcome TEXT NOT NULL,
                comparison TEXT,
                patch_hashes TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS experiment_history_key_id ON experiment_history(key, id DESC)")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def remember(self, key: str, diagnosis: str, outcome: str, comparison: dict | None, patch_hashes: list[str]) -> None:
        key = _text(key, "key", _MAX_KEY_CHARS)
        diagnosis = _text(diagnosis, "diagnosis", _MAX_DIAGNOSIS_CHARS, nonempty=False)
        outcome = _text(outcome, "outcome", _MAX_OUTCOME_CHARS)
        if type(patch_hashes) is not list:
            raise TypeError("patch_hashes must be a list of strings")
        if len(patch_hashes) > _MAX_PATCHES:
            raise ValueError("too many patch hashes")
        hashes = []
        for value in patch_hashes:
            if type(value) is not str:
                raise TypeError("patch hashes must be strings")
            value = value.strip()
            if len(value) > _MAX_HASH_CHARS or not _HASH.fullmatch(value):
                raise ValueError("patch hashes must be short hexadecimal fingerprints")
            if value not in hashes:
                hashes.append(value)
        comparison_json = _comparison(comparison)
        hashes_json = json.dumps(hashes, separators=(",", ":"))
        with self._lock, closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("INSERT INTO experiment_history(key,diagnosis,outcome,comparison,patch_hashes) VALUES(?,?,?,?,?)",
                           (key, diagnosis, outcome, comparison_json, hashes_json))
                db.execute("DELETE FROM experiment_history WHERE key=? AND id NOT IN (SELECT id FROM experiment_history WHERE key=? ORDER BY id DESC LIMIT ?)", (key, key, _MAX_PER_KEY))
                db.execute("DELETE FROM experiment_history WHERE id NOT IN (SELECT id FROM experiment_history ORDER BY id DESC LIMIT ?)", (_MAX_ROWS,))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def recall(self, key: str) -> dict[str, Any]:
        key = _text(key, "key", _MAX_KEY_CHARS)
        with self._lock, closing(self._connect()) as db:
            rows = db.execute("SELECT diagnosis,outcome,comparison,patch_hashes,created_at FROM experiment_history WHERE key=? ORDER BY id DESC LIMIT ?", (key, _MAX_PER_KEY)).fetchall()
        failed_hashes: set[str] = set()
        recent = []
        for diagnosis, outcome, comparison_json, hashes_json, created_at in rows:
            hashes = json.loads(hashes_json)
            if _is_failure(outcome):
                failed_hashes.update(hashes)
            recent.append({"diagnosis": diagnosis, "outcome": outcome,
                           "comparison": json.loads(comparison_json) if comparison_json is not None else None,
                           "patch_hashes": hashes, "at": created_at})
        return {"failed_hashes": sorted(failed_hashes), "recent": recent[:_RECENT_COUNT]}

    def priority(self, key: str) -> float:
        """Return a positive score: repeated use and failures reduce priority."""
        key = _text(key, "key", _MAX_KEY_CHARS)
        with self._lock, closing(self._connect()) as db:
            outcomes = [row[0] for row in db.execute("SELECT outcome FROM experiment_history WHERE key=?", (key,))]
        failures = sum(1 for outcome in outcomes if _is_failure(outcome))
        return 1.0 / (1.0 + len(outcomes) + 2.0 * failures)

