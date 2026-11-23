"""Durable, session-scoped review continuations for external handoffs."""
from __future__ import annotations

from dataclasses import dataclass
import sqlite3
from pathlib import Path
import re
import time


_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_COMMIT_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


class ReviewStoreError(RuntimeError):
    pass


class ReviewStoreConflict(ReviewStoreError):
    pass


@dataclass(frozen=True, slots=True)
class PendingExternalReview:
    session_id: str
    request_id: str
    commit: str
    title: str


class ExternalHandoffReviewStore:
    """SQLite CAS store; only trusted commit identity and display title are retained."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS pending_external_reviews (
                session_id TEXT NOT NULL,
                request_id TEXT NOT NULL,
                commit_id TEXT NOT NULL,
                title TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending', 'resuming', 'active')),
                updated_at REAL NOT NULL,
                PRIMARY KEY(session_id, commit_id),
                UNIQUE(session_id, request_id)
            )""")
            # A process restart abandons any in-progress resume claim. The dedicated
            # launcher is single-instance; its next session can safely retry it.
            db.execute("UPDATE pending_external_reviews SET state='pending' WHERE state IN ('resuming','active')")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, isolation_level="IMMEDIATE")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    @staticmethod
    def _validate(session_id: str, request_id: str, commit: str, title: str) -> None:
        if (type(session_id) is not str or not session_id or len(session_id) > 256
                or type(request_id) is not str or not _ID_RE.fullmatch(request_id)
                or type(commit) is not str or not _COMMIT_RE.fullmatch(commit)
                or type(title) is not str or not title or len(title.encode("utf-8")) > 240
                or any(ord(char) < 32 for char in title)):
            raise ValueError("invalid pending external review identity")

    def save_pending(self, session_id: str, request_id: str, commit: str, title: str) -> None:
        self._validate(session_id, request_id, commit, title)
        with self._connect() as db:
            row = db.execute("SELECT request_id,title,state FROM pending_external_reviews WHERE session_id=? AND commit_id=?",
                             (session_id, commit)).fetchone()
            if row is not None:
                if row["request_id"] != request_id or row["title"] != title or row["state"] != "active":
                    raise ReviewStoreConflict("session already has this commit under another review identity")
                db.execute("UPDATE pending_external_reviews SET updated_at=? WHERE session_id=? AND commit_id=?",
                           (time.time(), session_id, commit))
                return
            request_collision = db.execute("SELECT 1 FROM pending_external_reviews WHERE session_id=? AND request_id=?",
                                           (session_id, request_id)).fetchone()
            if request_collision:
                raise ReviewStoreConflict("review request ID is already bound to another commit")
            try:
                db.execute("INSERT INTO pending_external_reviews VALUES(?,?,?,?,?,?)",
                           (session_id, request_id, commit, title, "active", time.time()))
            except sqlite3.IntegrityError as exc:
                raise ReviewStoreConflict("pending review identity conflicts with an existing row") from exc

    def list_pending(self, session_id: str) -> tuple[PendingExternalReview, ...]:
        if type(session_id) is not str or not session_id or len(session_id) > 256:
            raise ValueError("invalid session identity")
        with self._connect() as db:
            rows = db.execute("SELECT session_id,request_id,commit_id,title FROM pending_external_reviews "
                              "WHERE session_id=? AND state='pending' ORDER BY updated_at DESC, request_id",
                              (session_id,)).fetchall()
        return tuple(PendingExternalReview(row["session_id"], row["request_id"], row["commit_id"], row["title"])
                     for row in rows)

    def claim_pending(self, session_id: str, commit: str) -> PendingExternalReview | None:
        if type(session_id) is not str or not session_id or type(commit) is not str or not _COMMIT_RE.fullmatch(commit):
            return None
        with self._connect() as db:
            cursor = db.execute("UPDATE pending_external_reviews SET state='resuming',updated_at=? "
                                "WHERE session_id=? AND commit_id=? AND state='pending'",
                                (time.time(), session_id, commit))
            if cursor.rowcount != 1:
                return None
            row = db.execute("SELECT session_id,request_id,commit_id,title FROM pending_external_reviews "
                             "WHERE session_id=? AND commit_id=? AND state='resuming'",
                             (session_id, commit)).fetchone()
        return PendingExternalReview(row["session_id"], row["request_id"], row["commit_id"], row["title"])

    def finish_claim(self, session_id: str, request_id: str, commit: str, *, new_request_id: str) -> bool:
        self._validate(session_id, new_request_id, commit, "valid")
        with self._connect() as db:
            row = db.execute("SELECT 1 FROM pending_external_reviews WHERE session_id=? AND request_id=? "
                             "AND commit_id=? AND state='resuming'", (session_id, request_id, commit)).fetchone()
            if row is None:
                return False
            collision = db.execute("SELECT 1 FROM pending_external_reviews WHERE session_id=? AND request_id=?",
                                   (session_id, new_request_id)).fetchone()
            if collision:
                raise ReviewStoreConflict("new review request ID already exists")
            cursor = db.execute("UPDATE pending_external_reviews SET request_id=?,state='active',updated_at=? "
                                "WHERE session_id=? AND request_id=? AND commit_id=? AND state='resuming'",
                                (new_request_id, time.time(), session_id, request_id, commit))
            return cursor.rowcount == 1

    def mark_pending(self, session_id: str, request_id: str, commit: str) -> bool:
        with self._connect() as db:
            cursor = db.execute("UPDATE pending_external_reviews SET state='pending',updated_at=? "
                                "WHERE session_id=? AND request_id=? AND commit_id=? AND state='active'",
                                (time.time(), session_id, request_id, commit))
            return cursor.rowcount == 1

    def reject_active(self, session_id: str, request_id: str, commit: str) -> bool:
        with self._connect() as db:
            cursor = db.execute("DELETE FROM pending_external_reviews WHERE session_id=? AND request_id=? "
                                "AND commit_id=? AND state='active'", (session_id, request_id, commit))
            return cursor.rowcount == 1

    def dismiss_pending(self, session_id: str, commit: str, *, expected_request_id: str | None = None) -> bool:
        if type(session_id) is not str or not session_id or type(commit) is not str or not _COMMIT_RE.fullmatch(commit):
            return False
        with self._connect() as db:
            if expected_request_id is None:
                cursor = db.execute("DELETE FROM pending_external_reviews WHERE session_id=? AND commit_id=? AND state='pending'",
                                    (session_id, commit))
            else:
                cursor = db.execute("DELETE FROM pending_external_reviews WHERE session_id=? AND commit_id=? "
                                    "AND request_id=? AND state='pending'",
                                    (session_id, commit, expected_request_id))
            return cursor.rowcount == 1

    def release_claim(self, session_id: str, request_id: str, commit: str, *, new_request_id: str | None = None) -> bool:
        if new_request_id is not None:
            return self.finish_claim(session_id, request_id, commit, new_request_id=new_request_id)
        with self._connect() as db:
            cursor = db.execute("UPDATE pending_external_reviews SET state='pending',updated_at=? "
                                "WHERE session_id=? AND request_id=? AND commit_id=? AND state='resuming'",
                                (time.time(), session_id, request_id, commit))
            return cursor.rowcount == 1


    def discard(self, session_id: str, commit: str, *, expected_request_id: str | None = None) -> bool:
        if type(session_id) is not str or type(commit) is not str:
            return False
        with self._connect() as db:
            if expected_request_id is None:
                cursor = db.execute("DELETE FROM pending_external_reviews WHERE session_id=? AND commit_id=?",
                                    (session_id, commit))
            else:
                cursor = db.execute("DELETE FROM pending_external_reviews WHERE session_id=? AND commit_id=? AND request_id=?",
                                    (session_id, commit, expected_request_id))
            return cursor.rowcount == 1
