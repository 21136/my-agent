from __future__ import annotations

import pytest

from agent import (
    _format_image_batch_receipts,
    _image_batch_has_unresolved_items,
    _make_image_batch_receipt,
)


@pytest.mark.parametrize("status", ["responded", "failed", "unattempted"])
def test_batch_receipt_is_one_auditable_record_per_batch(status):
    receipt = _make_image_batch_receipt(3, status, "vision-model", ["a.png", "b.png"])
    assert receipt == {
        "batch": 3,
        "status": status,
        "model": "vision-model",
        "image_count": 2,
        "paths": ["a.png", "b.png"],
    }
    assert _format_image_batch_receipts([receipt]) == f"Batch 3: {status} (2 images)"


def test_batch_receipt_rejects_unknown_status():
    with pytest.raises(ValueError):
        _make_image_batch_receipt(1, "complete", "vision-model", ["a.png"])


@pytest.mark.parametrize(
    "overrides",
    [
        {"failed_batches": 1},
        {"unattempted_images": 1},
        {"unprocessed_images": 1},
        {"resolution_failures": 1},
        {"oversized_images": 1},
        {"limit_exceeded": True},
        {"unscanned_entries_unknown": True},
    ],
)
def test_any_batch_or_discovery_gap_blocks_all_seen_claim(overrides):
    values = {
        "failed_batches": 0,
        "unattempted_images": 0,
        "unprocessed_images": 0,
        "resolution_failures": 0,
        "oversized_images": 0,
        "limit_exceeded": False,
        "unscanned_entries_unknown": False,
    }
    values.update(overrides)
    assert _image_batch_has_unresolved_items(**values) is True


def test_all_nonempty_batch_responses_have_no_processing_gap():
    assert _image_batch_has_unresolved_items(
        failed_batches=0,
        unattempted_images=0,
        unprocessed_images=0,
        resolution_failures=0,
        oversized_images=0,
        limit_exceeded=False,
        unscanned_entries_unknown=False,
    ) is False
