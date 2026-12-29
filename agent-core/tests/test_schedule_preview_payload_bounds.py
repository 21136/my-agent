"""Scheduling preview payload stays safe and useful for large work records."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from record_flow.work_records_schedule_preview import build_schedule_preview


def test_long_file_mention_uses_safe_default_instead_of_invalid_target():
    result = build_schedule_preview([{"kind": "project", "id": "p", "items": [{
        "item_id": "i", "priority": 3, "requirements": [{"requirement_id": "r",
        "text": "edit " + "a" * 241 + ".md", "status": "pending", "depends_on": [],
        "schedule_claim": None}],
    }]}])
    row = result["candidates"][0]
    assert row["suggested_read_targets"] == ["PROJECT.md", "README.md"]
    assert row["suggested_write_targets"] == ["NOTES.md"]


def test_many_unmet_dependencies_produce_bounded_truthful_blocked_reasons():
    refs = [f"missing-{i}" for i in range(40)]
    result = build_schedule_preview([{"kind": "project", "id": "p", "items": [{
        "item_id": "i", "priority": 3, "requirements": [{"requirement_id": "r",
        "text": "do work", "status": "pending", "depends_on": refs,
        "schedule_claim": None}],
    }]}])
    assert result["candidates"] == []
    reasons = result["blocked"][0]["reasons"]
    assert len(reasons) == 32
    assert "另有 9 条阻塞原因未显示" in reasons[-1]
