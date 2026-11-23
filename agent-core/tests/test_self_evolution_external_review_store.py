from __future__ import annotations

import pytest


ID_A = "00000000-0000-4000-8000-000000000001"
ID_B = "00000000-0000-4000-8000-000000000002"
ID_C = "00000000-0000-4000-8000-000000000003"
ID_D = "00000000-0000-4000-8000-000000000004"


def test_pending_review_survives_store_reopen_and_is_session_scoped(tmp_path):
    from self_evolution_external_review_store import ExternalHandoffReviewStore

    path = tmp_path / "external-reviews.sqlite3"
    first = ExternalHandoffReviewStore(path)
    first.save_pending("session-a", ID_A, "a" * 40, "Fix timeout")
    first.mark_pending("session-a", ID_A, "a" * 40)
    first.save_pending("session-b", ID_B, "b" * 40, "Fix resume")
    first.mark_pending("session-b", ID_B, "b" * 40)

    reopened = ExternalHandoffReviewStore(path)
    assert [(row.request_id, row.commit, row.title) for row in reopened.list_pending("session-a")] == [
        (ID_A, "a" * 40, "Fix timeout"),
    ]
    assert [(row.request_id, row.commit) for row in reopened.list_pending("session-b")] == [
        (ID_B, "b" * 40),
    ]
    assert reopened.list_pending("other-session") == ()


def test_review_claim_is_keyed_by_commit_and_rekeys_only_internal_confirmation_id(tmp_path):
    from self_evolution_external_review_store import ExternalHandoffReviewStore

    store = ExternalHandoffReviewStore(tmp_path / "reviews.sqlite3")
    store.save_pending("s", ID_A, "c" * 40, "Candidate")
    store.mark_pending("s", ID_A, "c" * 40)

    claimed = store.claim_pending("s", "c" * 40)
    assert claimed is not None and claimed.request_id == ID_A
    assert not store.claim_pending("s", "c" * 40)
    assert not store.finish_claim("s", ID_B, "c" * 40, new_request_id=ID_C)
    assert store.finish_claim("s", ID_A, "c" * 40, new_request_id=ID_C)
    assert store.list_pending("s") == ()  # active review is not a resumable pending item
    assert store.mark_pending("s", ID_C, "c" * 40)
    assert [(row.request_id, row.commit) for row in store.list_pending("s")] == [(ID_C, "c" * 40)]

    assert store.claim_pending("s", "c" * 40).request_id == ID_C
    assert store.release_claim("s", ID_C, "c" * 40)
    assert store.dismiss_pending("s", "c" * 40, expected_request_id=ID_C)
    assert store.list_pending("s") == ()


def test_one_pending_row_per_session_and_commit_refuses_collisions(tmp_path):
    from self_evolution_external_review_store import ExternalHandoffReviewStore, ReviewStoreConflict

    store = ExternalHandoffReviewStore(tmp_path / "reviews.sqlite3")
    store.save_pending("s", ID_A, "c" * 40, "Candidate")
    assert store.list_pending("s") == ()
    store.mark_pending("s", ID_A, "c" * 40)
    with pytest.raises(ReviewStoreConflict):
        store.save_pending("s", ID_B, "c" * 40, "Renamed or duplicate candidate")
    assert [(row.request_id, row.commit, row.title) for row in store.list_pending("s")] == [
        (ID_A, "c" * 40, "Candidate"),
    ]

